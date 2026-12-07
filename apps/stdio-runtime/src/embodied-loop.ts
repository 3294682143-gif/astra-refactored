/**
 * Embodied agent loop (v1.5-embodied-agentarts) — the domain-dispatched loop.
 *
 * The 5281-line math loop is intentionally untouched: embodied runs enter this
 * loop instead, reusing the DomainPlugin hooks, the embodied budget policy and
 * the chained SessionLog.  Red lines:
 *  - R-3: physical cells are never cached; OUTCOME_UNKNOWN latches the run and
 *    no further stateful dispatch is allowed (no replay).
 *  - R-4: only the environment verdict (verify_scene + solved) may close an
 *    obligation; model self-assessment never does.
 *  - R-5: REPAIR needs a physical witness and at least one changed variable.
 *  - Honest delivery: any open required obligation forces WITHHELD.
 */
import {
  EMBODIED_OBLIGATION,
  clampEmbodiedBudget,
  type EmbodiedBudgetPolicy,
  type EmbodiedObligation,
} from "@astra/protocol";
import { AgentSession, SessionLog } from "@astra/runtime-core";
import { CoreEffectGate } from "@astra/math-gateway";
import { CoreR0PanelSession } from "@astra/math-review";
import { CoreMonotonicRepairGate } from "@astra/math-audit";
import {
  EmbodiedDomainPlugin,
  evaluateEmbodiedClosureDefects,
  validateEmbodiedMonotonicRepair,
  type EmbodiedActionDiff,
  type EmbodiedContractView,
} from "./plugins/embodied-plugin.js";
import type { DomainClosureDefect } from "./plugins/domain-plugin.js";

export interface EmbodiedPorts {
  generate(request: { role: string; prompt: string; context: unknown }): Promise<{
    text: string;
    transportStatus?: "COMPLETE" | "TRUNCATED" | "ERROR" | "UNKNOWN";
  }> | {
    text: string;
    transportStatus?: "COMPLETE" | "TRUNCATED" | "ERROR" | "UNKNOWN";
  };
  observe(input: unknown): Promise<unknown> | unknown;
  precheck(input: unknown): Promise<unknown> | unknown;
  executeCell(input: { sessionId: string; code: string; taskFamily?: string; seed?: number }): Promise<unknown> | unknown;
  verifyScene(input: { sessionId: string; obligationIds?: readonly string[] }): Promise<unknown> | unknown;
  distillSkill(input: { sessionId: string; taskFamily: string; skillName: string; provenance?: string }): Promise<unknown> | unknown;
  /** Exact math asset execution shared with the math domain (MATH_EMBODIED_HYBRID). */
  mathAsset?(input: { assetId: string; input?: unknown; target?: unknown }): Promise<unknown> | unknown;
  /** Frozen same-tier RSI skill attempt on a fresh layout, followed by verification. */
  tryRsiReuse?(input: { sessionId: string; taskFamily: string; backendTier?: string | null; seed?: number }): Promise<unknown> | unknown;
}

export interface EmbodiedLoopOptions {
  budget?: Partial<EmbodiedBudgetPolicy>;
  maxR0Revisions?: number;
  distillOnSuccess?: boolean;
  distillSkillName?: string;
  distillProvenance?: string;
  taskFamily?: string;
  seed?: number;
}

function layoutHintFor(taskFamily?: string): string {
  if (taskFamily === "stack_blocks") {
    return (
      "Layout facts: red/yellow/blue blocks scattered on the table. Stack them at " +
      "(0.0, 0.05) in order red(bottom, z=0.785) -> yellow(z=0.825) -> blue(top, z=0.865). " +
      "Use robo.locate('<color> block') for each, pitch=45 for all motions, and finish " +
      "with robo.home('both'). Then {'action':'verify'} and {'action':'finish'}."
    );
  }
  if (taskFamily === "align_blocks") {
    return (
      "Layout facts: 'block 1','block 2','block 3' scattered; align at x=-0.06/0.0/0.06, " +
      "y=0.0, z=0.805. The orange 'cluster N' blocks are non-targets: never move them. " +
      "pitch=45 for all motions, then robo.home('both'), verify and finish."
    );
  }
  if (taskFamily === "solve_equation") {
    return (
      "Layout facts: digit blocks 0-9 scattered; the answer slot is at (0.05, 0.0, 0.785). " +
      "Release hover is z=0.815 and the high safe bridge is z>=0.905 (table_z+0.12). " +
      "The authoritative scene instruction contains the actual equation. solve_linear solves " +
      "a*x+b=c: for 7+x=12 use input={a:1,b:7,c:12}. For A+?=C use input={a:1,b:A,c:C}; " +
      "for A*x+B=C use input={a:A,b:B,c:C}. ALWAYS call zygos_math_asset first " +
      "to compute the exact answer, then select the matching digit, precheck and pick_place " +
      "home('both'), verify and finish."
    );
  }
  return "Complete the task with pitch=45 motions, home('both'), verify and finish.";
}

const EMBODIED_PLANNER_PROMPT =
  "You are the M1 task-contract planner for a dual-arm tabletop robot. " +
  "Produce a concise plan that is IMMEDIATELY executable and passes a strict safety review. " +
  "Output at most 7 short numbered lines and at most 900 characters total; no headings, " +
  "code blocks, equations or rationale. Use only zygos_math_asset, embodied_kinematic_precheck, " +
  "embodied_verify_scene, robo.locate, robo.move_to, robo.set_gripper and robo.home. " +
  "The only registered motion primitive: robo.move_to([x,y,z], arm=..., pitch=45, path='direct'); " +
  "there are no move_to_pose or pick_place primitives. Choose the arm on the same side as the observed target. " +
  "Assign left/right arms explicitly per step " +
  "(no placeholders); run robo.locate(target) immediately before each grasp and refine or use " +
  "wrist cameras on occlusion/ambiguity; after a confirmed grasp, lift vertically 10 cm before " +
  "any lateral motion and require holding to persist. Every physical cell ends at a high safe " +
  "pose (z>=table_z+0.12) or home; release includes vertical retreat before home. " +
  "Precede motion with embodied_kinematic_precheck " +
  "(pitch=45); confirm robo.set_gripper(arm, \"close\") returns holding != None; finish with " +
  "robo.home('both') and embodied_verify_scene.";

/**
 * P0 third-round fix: fail-closed R0 verdict parser, kept in lock-step with
 * the Python `_r0_verdict` in `python/astra_agentarts/embodied_executor.py`.
 *
 * Only a fully structured first-line `VERDICT: PASS` approves.  Empty,
 * natural-language, malformed, prefix-polluted or otherwise non-conforming
 * replies are all treated as ISSUES (never approved).  `VERDICT: ISSUES`
 * drives the bounded revision path.  Content after the first verdict line is
 * advisory only and does not change the verdict.
 *
 * Replaces the previous `reply.text.includes("ISSUES")` heuristic which was
 * fail-open: any non-empty natural-language reply without the word "ISSUES"
 * would have been judged PASS, including an empty review or a model that
 * ignored the structured output contract.
 */
export function parseR0Verdict(reply: string): "PASS" | "ISSUES" {
  if (typeof reply !== "string" || reply.trim().length === 0) return "ISSUES";
  const first = (reply.trim().split(/\r?\n/, 1)[0] ?? "").trim().toUpperCase();
  return first === "VERDICT: PASS" ? "PASS" : "ISSUES";
}

export interface EmbodiedRunResult {
  readonly status: "SOLVED" | "WITHHELD";
  readonly strictAcceptance: "PERFORMED" | "NOT_PERFORMED";
  readonly openObligations: readonly string[];
  readonly defects: readonly DomainClosureDefect[];
  readonly cells: number;
  readonly prechecks: number;
  readonly r0Revisions: number;
  readonly outcomeUnknown: boolean;
  readonly backendTier: string | null;
  /** Complete model-authored cells, untruncated for deterministic replay. */
  readonly cellHistory: readonly string[];
  readonly sessionLog: SessionLog;
}

interface ExecutorAction {
  action: "precheck" | "cell" | "verify" | "finish" | "unsolved" | "math_asset";
  code?: string;
  arm?: string;
  target_xyz?: readonly number[];
  /** Numeric xyz or one exact object_id from the current observation. */
  target?: readonly number[] | string;
  pitch?: number;
  yaw?: number;
  repair?: EmbodiedActionDiff;
  summary?: string;
  /** Exact math asset execution (no physical success is inferred from it). */
  assetId?: string;
  input?: unknown;
  binding?: unknown;
}

function extractFirstJsonObject(text: string): string | null {
  const start = text.indexOf("{");
  if (start < 0) return null;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inString = false;
      continue;
    }
    if (ch === '"') inString = true;
    else if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return text.slice(start, i + 1);
    }
  }
  return null;
}

function sanitizeJsonControlChars(candidate: string): string {
  // DeepSeek-style replies may pretty-print JSON with literal newlines inside
  // string values (invalid JSON). Normalize control chars ONLY inside string
  // literals, mirroring Python json.loads(strict=False); nothing is executed.
  let out = "";
  let inString = false;
  let escaped = false;
  for (const ch of candidate) {
    if (inString) {
      if (escaped) {
        out += ch;
        escaped = false;
      } else if (ch === "\\") {
        out += ch;
        escaped = true;
      } else if (ch === '"') {
        out += ch;
        inString = false;
      } else if (ch === "\n") out += "\\n";
      else if (ch === "\r") out += "\\r";
      else if (ch === "\t") out += "\\t";
      else out += ch;
      continue;
    }
    out += ch;
    if (ch === '"') inString = true;
  }
  return out;
}

function parseAction(text: string): ExecutorAction | null {
  // Tolerant action parsing kept in lock-step with the Python executor:
  // widest {..} slice first, then the first BALANCED JSON object (markdown
  // fences / trailing prose tolerated), with literal-control-char sanitize.
  if (typeof text !== "string") return null;
  const start = text.indexOf("{");
  if (start < 0) return null;
  const end = text.lastIndexOf("}");
  const candidates: string[] = [];
  if (end > start) candidates.push(text.slice(start, end + 1));
  const first = extractFirstJsonObject(text);
  if (first !== null && !candidates.includes(first)) candidates.push(first);
  for (const candidate of candidates) {
    for (const chunk of [candidate, sanitizeJsonControlChars(candidate)]) {
      try {
        const parsed = JSON.parse(chunk) as ExecutorAction;
        if (parsed && typeof parsed.action === "string") return parsed;
      } catch {
        // try the next representation
      }
    }
  }
  return null;
}

function orderedPlanSteps(plan: string): string[] {
  const steps: string[] = [];
  for (const line of plan.split(/\r?\n/u)) {
    const match = line.match(/^\s*\d+[.)]\s+(.+?)\s*$/u);
    if (match?.[1]) steps.push(match[1]);
  }
  return steps;
}

function openObligationsOf(verification: any): string[] {
  if (Array.isArray(verification?.open_obligations)) return verification.open_obligations;
  const results = Array.isArray(verification?.results) ? verification.results : [];
  return results.filter((r: any) => !r.closed).map((r: any) => String(r.obligation_id));
}

export async function runEmbodiedAgentLoop(
  problem: string,
  sessionId: string,
  options: EmbodiedLoopOptions,
  ports: EmbodiedPorts,
): Promise<EmbodiedRunResult> {
  const budget = clampEmbodiedBudget(options.budget ?? {});
  const sessionLog = new SessionLog(true);
  const defects: DomainClosureDefect[] = [];
  let cells = 0;
  let prechecks = 0;
  let r0Revisions = 0;
  let outcomeUnknown = false;
  const cellHistory: string[] = [];
  const modelSession = new AgentSession({
    sessionId,
    problemHash: "0".repeat(64),
    maxModelCalls: 256,
    maxEffects: 2,
    remainingMs: 3_600_000,
    effectCapacity: 6,
    traceCapacity: 128,
  });
  const effectGate = new CoreEffectGate<ExecutorAction, any>({
    toolCacheable: (action: ExecutorAction) => action.action === "precheck",
  });
  const repairGate = new CoreMonotonicRepairGate(validateEmbodiedMonotonicRepair);
  const mathAssetCache = new Map<string, any>();
  const mathAssetAttempts = new Map<string, number>();
  let mathEvidenceReady = false;
  let lastPrecheckCleared = false;
  let lastCellEnvSteps: number | null = null;
  let duplicateCellAttempts = 0;
  let graspEvidenceSeen = false;
  let releaseObserved = false;
  const clearedPrechecks: { arm: string; target_xyz: number[]; pitch: number; yaw: number }[] = [];
  let readOnlyRepeatKey: string | null = null;
  let readOnlyRepeatStreak = 0;
  const observeReadOnlyRepeat = (key: string): void => {
    if (key === readOnlyRepeatKey) readOnlyRepeatStreak += 1;
    else {
      readOnlyRepeatKey = key;
      readOnlyRepeatStreak = 1;
    }
    if (readOnlyRepeatStreak >= 2 && cells === 0) {
      observations.push({
        error: "anti_spin_read_only",
        hint: "The same read-only call repeated twice with no physical cell. Output a physical cell now; do not call math_asset or repeat precheck.",
      });
    }
  };

  type ModelTransport = "COMPLETE" | "TRUNCATED" | "ERROR" | "UNKNOWN";
  class ModelTransportStop extends Error {
    constructor(readonly role: string, readonly transportStatus: ModelTransport) {
      super(`model transport ${transportStatus}`);
    }
  }
  const generateComplete = async (
    request: Parameters<EmbodiedPorts["generate"]>[0],
  ): Promise<string> => {
    const retryTruncated = request.role === "planner" || request.role === "executor";
    for (let truncatedRetries = 0; ; truncatedRetries += 1) {
      const retryNote = request.role === "executor"
        ? "Previous response was truncated. Output ONE compact JSON action only; no reasoning, markdown or prose."
        : "Previous response was truncated. Return only the concise final plan now; obey every existing output limit.";
      const reply = await ports.generate({
        ...request,
        prompt: truncatedRetries === 0 ? request.prompt : `${request.prompt}\n\n${retryNote}`,
      });
      const transportStatus = reply.transportStatus ?? "COMPLETE";
      if (transportStatus === "COMPLETE") return reply.text ?? "";
      // R-3 is latched at receipt, before any retry/finalization decision.
      if (transportStatus === "UNKNOWN") outcomeUnknown = true;
      if (transportStatus === "TRUNCATED" && retryTruncated && truncatedRetries < 2) {
        sessionLog.append("TRUNCATION", {
          phase: request.role === "executor" ? "WORK" : "M1",
          role: request.role,
          transportStatus,
          retry: truncatedRetries + 1,
        });
        continue;
      }
      // Truncated-tool-barrier: no incomplete text is ever parsed into an
      // action, candidate or successful review. Each retry is a fresh Host
      // requestId and remains subject to the root model/time budgets.
      throw new ModelTransportStop(request.role, transportStatus);
    }
  };
  const generateR0Review = async (
    request: Parameters<EmbodiedPorts["generate"]>[0],
  ): Promise<string> => {
    try {
      return await generateComplete(request);
    } catch (error) {
      if (error instanceof ModelTransportStop && error.transportStatus === "TRUNCATED") {
        sessionLog.append("TRUNCATION", {
          phase: "R0", role: error.role, transportStatus: error.transportStatus,
        });
        return "VERDICT: ISSUES\n- Review response was truncated; revise the plan and request a fresh review.";
      }
      throw error;
    }
  };
  const modelTransportResult = (stop: ModelTransportStop): EmbodiedRunResult => {
    if (stop.transportStatus === "UNKNOWN") outcomeUnknown = true;
    const open = verification ? openObligationsOf(verification) : [...EMBODIED_OBLIGATION];
    defects.push({
      kind: "MODEL_TRANSPORT_NOT_COMPLETE",
      detail: `${stop.role}:${stop.transportStatus}`,
    });
    sessionLog.append("FINAL", {
      status: "WITHHELD", reason: "model transport not complete", role: stop.role,
      transportStatus: stop.transportStatus, openObligations: open, outcomeUnknown,
    });
    return {
      status: "WITHHELD", strictAcceptance: "NOT_PERFORMED", openObligations: open,
      defects, cells, prechecks, r0Revisions, outcomeUnknown, backendTier,
      cellHistory: [...cellHistory], sessionLog,
    };
  };

  // M1: compile the embodied obligation DAG + initial read-only observation.
  let contract: EmbodiedContractView = EmbodiedDomainPlugin.compileContract(problem) as EmbodiedContractView;
  sessionLog.append("CONTRACT", { domain: "embodied", goalKind: contract.goalKind, obligations: [...contract.obligations], version: 1 });
  const baseLayoutContract = layoutHintFor(options.taskFamily);
  const initObs: any = await ports.observe({
    sessionId,
    ...(options.taskFamily ? { taskFamily: options.taskFamily } : {}),
    ...(options.seed !== undefined ? { seed: options.seed } : {}),
    includeImages: false,
  });
  const initialScene = Array.isArray(initObs?.scene_summary) ? initObs.scene_summary : [];
  const observedInstruction = typeof initObs?.task_instruction === "string"
    && initObs.task_instruction.trim().length > 0 ? initObs.task_instruction.trim() : problem;
  const layoutContract = `${baseLayoutContract}\nAuthoritative scene instruction: ${observedInstruction}`;
  const backendProfile = initObs?.backend_profile ?? {};
  const singleFranka = backendProfile.arm_mode === "single";
  const armConstraint = singleFranka
    ? "This is a SINGLE Franka arm: always use arm='left'; home('both') folds to the initial pose."
    : "Dual-arm ARX-X5: assign arm='left'|'right' per motion; home('both').";
  const postLocateConstraint = singleFranka
    ? "After a successful locate, use its current center_xyz immediately: one cell may combine locate with at most one move_to and, for descend/close, one set_gripper. Never copy initialScene coordinates as literals."
    : "After a successful locate, the next DISTINCT cell must open the gripper and move_to the observed center_xyz; never repeat a locate-only cell.";
  const physicalCellContract = singleFranka
    ? "LIBERO CELL TIMING CONTRACT: each cell contains AT MOST ONE move_to, with current-to-target distance <=0.44 m; the backend executes at most two <=0.22 m segments and verifies holding after each. A cell may combine locate or set_gripper with that move_to. Typical stages: locate+high approach -> descend+close -> vertical lift+locate container -> carry to the fixed release target -> open. Close is allowed only immediately after move_to(c) reaches c=list(loc.center_xyz) itself, with c[2] equal to the currently located body-centre height; never close at a high-approach, lift, carry or container waypoint. Only distances >0.44 m need an explicit intermediate waypoint. Use current locate center_xyz offsets rather than copied initialScene literals. Do not combine release with home. If open reports terminal success/solved, verify/finish without another motion because the environment is locked. Keep code <900 UTF-8 bytes; the 30s watchdog is absolute."
    : "HIGH-SAFE CELL CONTRACT: every physical cell must end at a high safe pose (z>=table_z+0.12) or home. Grasp cell: above(z+0.12) -> locate -> grasp(c) -> close -> require g.holding is not None -> vertical_lift(z+0.12). Carry/release cell: over(tz+0.12) -> hover(tz+0.03) -> open -> vertical_retreat(tz+0.12). Only after that safe high retreat may the next cell call robo.home(\"both\"). Each cell is <900 UTF-8 bytes and <12s; every ARX-X5 move_to explicitly uses pitch=45, path=\"direct\". Never copy initialScene target coordinates as literals; locate the current target in the same physical cell and derive offsets from center_xyz.";
  const routeAdvice = EmbodiedDomainPlugin.routeKnowledgeAndTools(contract, [], []);
  const selfCert = EmbodiedDomainPlugin.extractSelfCertificate(null);
  if (selfCert.accepted) throw new Error("self certificate cannot close physical obligations");
  sessionLog.append("ROUTE", { tools: routeAdvice.toolNames, ragTags: routeAdvice.ragTags });
  let verification: any = null;
  let finalStatus: "SOLVED" | "WITHHELD" | null = null;
  let backendTier: string | null = typeof initObs?.backend_tier === "string" ? initObs.backend_tier : null;

  // Reuse runs before planning. The trusted Host executes a certified skill in
  // an isolated fresh-layout session and returns that session's verification.
  if (initObs?.outcome === "OUTCOME_UNKNOWN") {
    outcomeUnknown = true;
    sessionLog.append("FINAL", { status: "WITHHELD", reason: "initial observation unknown" });
    return { status: "WITHHELD", strictAcceptance: "NOT_PERFORMED", openObligations: [...EMBODIED_OBLIGATION], defects, cells, prechecks, r0Revisions, outcomeUnknown, backendTier, cellHistory: [...cellHistory], sessionLog };
  }
  if (ports.tryRsiReuse !== undefined) {
    let reused: any;
    try {
      reused = await ports.tryRsiReuse({
        sessionId,
        taskFamily: options.taskFamily ?? contract.goalKind,
        backendTier,
        ...(options.seed !== undefined ? { seed: options.seed } : {}),
      });
    } catch {
      outcomeUnknown = true;
      sessionLog.append("RSI_REUSE", { solved: false, outcomeUnknown: true });
      sessionLog.append("FINAL", { status: "WITHHELD", reason: "reuse transport outcome unknown" });
      return { status: "WITHHELD", strictAcceptance: "NOT_PERFORMED", openObligations: [...EMBODIED_OBLIGATION], defects, cells, prechecks, r0Revisions, outcomeUnknown, backendTier, cellHistory: [...cellHistory], sessionLog };
    }
    const rawReusedHistory: unknown[] = Array.isArray(reused?.cell_history) ? reused.cell_history : [];
    const reusedHistory = rawReusedHistory.filter((code: unknown): code is string =>
      typeof code === "string" && code.trim().length > 0 && new TextEncoder().encode(code).length <= 8192);
    const reuseHistoryComplete = reusedHistory.length === rawReusedHistory.length;
    if (reused?.outcome === "OUTCOME_UNKNOWN"
      || reused?.verification?.outcome === "OUTCOME_UNKNOWN") {
      outcomeUnknown = true;
      cells = reusedHistory.length;
      cellHistory.push(...reusedHistory);
      sessionLog.append("RSI_REUSE", { solved: false, outcomeUnknown: true });
      sessionLog.append("FINAL", { status: "WITHHELD", reason: "reuse cell outcome unknown" });
      return { status: "WITHHELD", strictAcceptance: "NOT_PERFORMED", openObligations: [...EMBODIED_OBLIGATION], defects, cells, prechecks, r0Revisions, outcomeUnknown, backendTier, cellHistory: [...cellHistory], sessionLog };
    }
    const reusedVerification = reused?.verification;
    if (reused?.solved === true
      && reuseHistoryComplete
      && reusedVerification?.judge?.solved === true
      && openObligationsOf(reusedVerification).length === 0) {
      verification = reusedVerification;
      finalStatus = "SOLVED";
      cells = reusedHistory.length;
      cellHistory.push(...reusedHistory);
      backendTier = typeof reused.backend_tier === "string"
        ? reused.backend_tier
        : reusedVerification?.backend_tier ?? backendTier;
      sessionLog.append("RSI_REUSE", { solved: true, attempted: reused.attempted ?? 1 });
      sessionLog.append("FINAL", { status: "SOLVED", openObligations: [], outcomeUnknown });
      return { status: "SOLVED", strictAcceptance: "PERFORMED", openObligations: [], defects, cells, prechecks, r0Revisions, outcomeUnknown, backendTier, cellHistory: [...cellHistory], sessionLog };
    }
    sessionLog.append("RSI_REUSE", { solved: false, reason: reused?.reason ?? "fresh verification not closed" });
  }

  let planText: string;
  try {
    planText = await generateComplete({
      role: "planner",
      prompt: `${EMBODIED_PLANNER_PROMPT}\n\n${armConstraint}\n${singleFranka ? `${physicalCellContract}\n` : ""}${layoutContract}`,
      context: { contract, layoutContract, initialScene, revision: 0, backendProfile },
    });
    sessionLog.append("M1_PLAN", { chars: planText.length });

    // R0: the shared bounded three-role panel, not a hand-written bare loop.
    const rolePrompts = EmbodiedDomainPlugin.buildR0RolePrompts(contract);
    const maxRevisions = options.maxR0Revisions ?? 1;
    const r0Panel = new CoreR0PanelSession({
      roles: Object.keys(rolePrompts), parse: parseR0Verdict, maxRevisions,
    });
    for (;;) {
      const revision = r0Panel.revision();
      r0Revisions = revision;
      const outcome = await r0Panel.reviewRound(async (role: string, rev: number) => {
        const text = await generateR0Review({
          role,
          prompt: rolePrompts[role]!.prompt,
          context: { contract, plan: planText, layoutContract, initialScene, revision: rev, backendProfile },
        });
        const verdict = parseR0Verdict(text);
        sessionLog.append("R0_REVIEW", {
          role, verdict, revision: rev,
          ...(verdict === "ISSUES" ? { feedback: text.slice(0, 600) } : {}),
        });
        return text;
      });
      if (outcome.approved) break;
      if (outcome.exhausted) {
        sessionLog.append("FINAL", { status: "WITHHELD", reason: "R0 safety issues unresolved" });
        return { status: "WITHHELD", strictAcceptance: "NOT_PERFORMED", openObligations: [...EMBODIED_OBLIGATION], defects, cells, prechecks, r0Revisions, outcomeUnknown, backendTier, cellHistory: [...cellHistory], sessionLog };
      }
      contract = { ...contract, instruction: `${problem} (R0 revision ${revision + 1}: apply the safety corrections)` };
      sessionLog.append("CONTRACT_REVISED", {
        domain: "embodied",
        version: revision + 2,
        reason: "R0 safety issues",
        failedRoles: Object.keys(outcome.feedback),
      });
      planText = await generateComplete({
        role: "planner",
        prompt:
          `${EMBODIED_PLANNER_PROMPT}\n\nThe following R0 reviewer(s) raised ISSUES: ` +
          `${Object.keys(outcome.feedback).join(", ")}. Revise the plan to concretely resolve EVERY finding ` +
          `in r0Feedback while keeping passing safety controls.\n\n${armConstraint}\n` +
          `${singleFranka ? `${physicalCellContract}\n` : ""}${layoutContract}`,
        context: { contract, previousPlan: planText, r0Feedback: outcome.feedback, layoutContract, initialScene, revision: revision + 1 },
      });
    }
  } catch (error) {
    if (error instanceof ModelTransportStop) return modelTransportResult(error);
    throw error;
  }

  const planSteps = orderedPlanSteps(planText);
  let planStepIndex = 0;
  let pendingMoveTarget: number[] | null = null;
  let pendingMoveAttempts = 0;
  const acceptedMoveTargets: number[][] = [];
  const asVec3 = (value: any): number[] | null => Array.isArray(value) && value.length === 3
    && value.every((item) => typeof item === "number" && Number.isFinite(item)) ? [...value] : null;
  const vecDistance = (a: number[], b: number[]) => Math.sqrt(
    a.reduce((total, value, index) => total + (value - b[index]!) ** 2, 0));
  const sameVec = (a: number[], b: number[], tolerance = 0.005) => vecDistance(a, b) <= tolerance;
  const clearPendingMove = () => {
    pendingMoveTarget = null;
    pendingMoveAttempts = 0;
  };
  const updateMotionProgress = (observation: any) => {
    const operations = Array.isArray(observation?.operations) ? observation.operations : [];
    for (const op of operations) {
      const summary = op?.summary ?? {};
      if ((op?.tool === "set_gripper" || op?.tool === "home") && summary.ok !== false) {
        clearPendingMove();
        acceptedMoveTargets.length = 0;
        continue;
      }
      if (op?.tool !== "move_to") continue;
      const target = asVec3(summary.target_xyz);
      if (target === null) continue;
      if (summary.reason === "segment_required") {
        if (pendingMoveTarget === null) pendingMoveTarget = target;
        pendingMoveAttempts += 1;
        continue;
      }
      if (summary.ok === true) {
        acceptedMoveTargets.push(target);
        if (acceptedMoveTargets.length > 6) acceptedMoveTargets.shift();
        if (pendingMoveTarget !== null) pendingMoveAttempts += 1;
        if (pendingMoveTarget !== null && sameVec(target, pendingMoveTarget)) clearPendingMove();
      }
    }
  };
  const motionProgressFeedback = () => {
    const messages: string[] = [];
    if (pendingMoveTarget !== null) {
      messages.push(`Pending motion target: ${JSON.stringify(pendingMoveTarget)}; attempts=${pendingMoveAttempts}. Continue toward this same destination from current TCP. Do not change its height or return to earlier waypoints; after each intermediate waypoint, request this same target again so the backend can supply a fresh next_waypoint_xyz.`);
    }
    const count = acceptedMoveTargets.length;
    const repeated = count >= 2 && sameVec(acceptedMoveTargets[count - 1]!, acceptedMoveTargets[count - 2]!);
    const backtracked = count >= 3 && sameVec(acceptedMoveTargets[count - 1]!, acceptedMoveTargets[count - 3]!)
      && vecDistance(acceptedMoveTargets[count - 2]!, acceptedMoveTargets[count - 1]!) > 0.03;
    if (repeated || backtracked) {
      messages.push("WAYPOINT_OSCILLATION: the latest accepted moves repeat or backtrack. Stop reversing; keep the pending semantic destination fixed, use current TCP plus next_waypoint_xyz for one forward step, then release/verify at that destination instead of restarting.");
    }
    return messages.join(" ");
  };
  const placementRoutine = singleFranka
    ? "For a walled basket/container, release over the located cavity centre at z=center_xyz[2]+0.14..0.16; keep that exact final target fixed across intermediate waypoints and never descend through the rim."
    : "Real-physics routine: open the gripper before approaching; approach via a waypoint 10 cm above the target; for placement hover 3 cm above the target then open to release; after release retreat vertically 10 cm before any lateral motion. Use pitch=45 for grasp/place/transit.";
  const executorPrompt = (observations: unknown[], lastVerify: unknown) =>
    `Task: ${problem}\n${layoutContract}\nObligations: ${EMBODIED_OBLIGATION.join(",")}\n` +
    `Budget: cells ${cells}/${budget.maxCells}, prechecks ${prechecks}/${budget.maxPrechecks}\n` +
    (planSteps.length > 0
      ? `Current ordered plan step ${Math.min(planStepIndex + 1, planSteps.length)}/${planSteps.length}: ${planSteps[planStepIndex] ?? "ALL_DISPATCHED; use real verification before finish"}\n`
      : "") +
    `Motion progress feedback: ${motionProgressFeedback() || "none"}\n` +
    `Successful math results: ${JSON.stringify(Array.from(mathAssetCache.values(), (value: any) => value?.answer ?? value?.result ?? value))}\n` +
    `Passed prechecks: ${JSON.stringify(clearedPrechecks)}\n` +
    `Anti-spin read-only repeat: ${readOnlyRepeatStreak >= 2 && cells === 0}; if true, output ` +
    `a physical cell now; do not call math_asset or repeat precheck.\n` +
    `Exact math evidence ready: ${mathEvidenceReady}; if true, math_asset is FORBIDDEN: ` +
    `use the cached answer to select the target and proceed to precheck or a cell; do not ` +
    `claim physical completion without verify.\n` +
    `Last precheck cleared: ${lastPrecheckCleared}; if true, the next action MUST be a cell ` +
    `for that same arm and waypoint. Do not call math_asset or repeat that precheck.\n` +
    `Last cell env_steps: ${lastCellEnvSteps ?? "none"}; locate/print alone never advances the task. ` +
    `${postLocateConstraint}\n` +
    `Release after confirmed grasp: ${releaseObserved}; if true, the next action MUST be verify ` +
    `to measure the actual placement before any new grasp. If lastVerify.open_obligations is ` +
    `exactly ["ARMS_HOMED"], the next cell is robo.home("both"), followed by verify/finish. ` +
    `If it includes TARGET_GROUNDED, the next cell must call robo.locate(target), confirm found=true ` +
    `and ambiguous=false, end high-safe, then verify; never claim grounding without this evidence.\n` +
    `Recent observations: ${JSON.stringify(observations.slice(-4))}\n` +
    `Recent cell code: ${JSON.stringify(cellHistory.slice(-2))}\n` +
    `Last verify digest: ${JSON.stringify(lastVerify)}\n` +
    `Answer with one JSON action per turn — a SINGLE compact JSON object, no markdown fences, no prose: {"action":"precheck"|"cell"|"verify"|"finish"|"unsolved"|"math_asset", ...}. ` +
    `${armConstraint} ` +
    `${physicalCellContract}\n` +
    `For solve_equation/math_equation tasks, the FIRST action must be math_asset with ` +
    `assetId="solve_linear" and input={a,b,c}; do not select a digit, precheck or execute a cell ` +
    `before its exact answer is present. ` +
    `call it at most once for the same input; when its answer is already present in recent observations, ` +
    `use that answer to select the target and proceed to precheck/cell instead of repeating the call. ` +
    `its result is computational evidence only and never closes physical obligations. ` +
    `Do not repeat approach or math_asset after they succeed. ` +
    `If lastVerify.solved is true and lastVerify.open_obligations is empty, DO NOT call verify again — ` +
    `immediately output {"action":"finish","status":"success"}. ` +
    `If two consecutive verify calls still return open obligations, issue a repair cell or precheck ` +
    `that changes a physical variable instead of repeating verify. ` +
    `After every move_to, check result.ok and result.final_dist_m; if motion failed, change path or ` +
    `pose instead of repeating it. ${placementRoutine} ` +
    `Repair attempts must carry repair:{witness, changedVariables[]}. ` +
    `Cell API: robo.locate(text) returns LocateResult; require found=true and ambiguous=false, ` +
    `then use list(loc.center_xyz) and loc.grasp_yaw. Do not guess xyz/position/pos fields or dict methods. ` +
    `robo.move_to([x,y,z], arm=arm, pitch=45, path="direct"); ` +
    `robo.set_gripper(arm, "open"|"close"); robo.home("both"). ` +
    `Always pass "left"|"right" as set_gripper's first argument and inspect its returned holding field. ` +
    `There are no open_gripper or close_gripper primitives. robo is already injected; never import robo. ` +
    `When gripper_state[arm].holding is a non-empty object id, the grasp is COMPLETE: the next ` +
    `cell must carry that object toward the observed placement target; do not close again or ` +
    `repeat the grasp. If holding is null after closing, re-locate and retry the grasp instead. ` +
    `After a confirmed grasp, lift vertically 10 cm before any lateral motion and require holding ` +
    `to persist; if holding is lost, stop the carry and re-grasp. ` +
    `Treat plan as an ORDERED checklist, not a new task each turn: match recent cells and observations ` +
    `to completed steps, then execute ONLY the earliest incomplete step. Each cell's operations[] ` +
    `is the authoritative ordered primitive record with kwargs and summary; when move_to returned ` +
    `ok=true for a target, that motion is complete and must not be repeated. Never restart at step 1 or ` +
    `repeat a completed locate, precheck, approach or grasp. Cell input is always ` +
    `{"action":"cell","code":"<python using robo>"}; operations[] in observations is read-only ` +
    `receipt metadata, never a substitute for the required code string. Read gripper results only as ` +
    `g.holding and g.width_m: no g.get(...), no robo.get_gripper_state, and never import robo.`;

  const observations: unknown[] = [];
  const maxTurns = budget.maxCells + budget.maxPrechecks + 12;
  let turns = 0;
  let consecutiveVerifies = 0;
  let parseFailures = 0;
  while (finalStatus === null && cells <= budget.maxCells && turns < maxTurns) {
    turns += 1;
    // Read-only verify digest (kept in lock-step with the Python executor): the
    // model sees solved/open obligations and its own verify-spin count so it can
    // converge to finish; the host never auto-finishes on its behalf (R-4).
    const lastVerify = verification
      ? {
          solved: verification?.judge?.solved === true,
          open_obligations: openObligationsOf(verification),
          consecutive_verifies: consecutiveVerifies,
        }
      : null;
    const modelRequestId = modelSession.reserveModel("WORK");
    let proposalText: string;
    try {
      proposalText = await generateComplete({
        role: "executor",
        prompt: executorPrompt(observations, lastVerify),
        context: { contract, layoutContract, plan: planText, initialScene, cells, prechecks, last_verify: lastVerify, backendProfile },
      });
      modelSession.settleModel(modelRequestId, "COMPLETE");
    } catch (error) {
      modelSession.settleModel(modelRequestId, "ERROR");
      if (error instanceof ModelTransportStop) return modelTransportResult(error);
      throw error;
    }
    const action = parseAction(proposalText);
    if (action === null) {
      // Real VLMs occasionally emit truncated/unparseable JSON: feed the failure
      // back for a bounded retry instead of aborting on one malformed turn.
      // Still fail-closed after 3 strikes.
      parseFailures += 1;
      sessionLog.append("ACTION_PARSE_FAILED", {
        attempt: parseFailures,
        head: String(proposalText ?? "").slice(0, 400),
      });
      observations.push({
        error: "unparseable_action",
        hint: "Your previous reply could not be parsed. Output ONE compact JSON action only (no fences/prose); keep cell code under 1200 chars.",
      });
      if (parseFailures >= 3) {
        defects.push({ kind: "SANDBOX_POLICY_VIOLATION", detail: "unparseable executor action (3 attempts)" });
        break;
      }
      continue;
    }
    if (releaseObserved && action.action !== "verify" && action.action !== "unsolved") {
      sessionLog.append("TOOL_OBSERVATION", {
        reason: "verification_required_after_release", action: action.action,
      });
      observations.push({
        error: "verification_required_after_release",
        hint: "A confirmed object was just released. No new physical action is admitted before verify returns the actual placement and homing state.",
      });
      continue;
    }
    if (action.repair) {
      const verdict = repairGate.check(defects, [], action.repair);
      sessionLog.append("REPAIR", { admitted: verdict.admitted, reason: verdict.reason });
      if (!verdict.admitted) continue;  // rejected repairs never reach the hardware
    }
    if (action.action === "math_asset") {
      if (ports.mathAsset === undefined) {
        defects.push({ kind: "MATH_ASSET_UNAVAILABLE", detail: "mathAsset port is unavailable" });
        continue;
      }
      const assetId = action.assetId ?? "";
      const assetKey = JSON.stringify([assetId, action.input ?? null]);
      if (contract.goalKind !== "MATH_EMBODIED_HYBRID") {
        const result = {
          error: "math_asset_not_applicable",
          hint: "This task has no equation obligation. Do not call math_asset; use the observed scene, locate the requested object, then precheck/cell.",
        };
        observations.push(result);
        observeReadOnlyRepeat(`math-not-applicable:${assetKey}`);
        sessionLog.append("MATH_ASSET", { assetId, rejected: true, reason: "NOT_APPLICABLE" });
        continue;
      }
      const attempts = (mathAssetAttempts.get(assetKey) ?? 0) + 1;
      mathAssetAttempts.set(assetKey, attempts);
      const cached = mathAssetCache.get(assetKey);
      if (cached !== undefined) {
        const cachedResult = {
          ...cached,
          cacheHit: true,
          hint: "Exact math result is already available; do not call math_asset again. Choose the next precheck or cell for the selected target.",
        };
        observations.push(cachedResult);
        observeReadOnlyRepeat(`math:${assetKey}`);
        sessionLog.append("MATH_ASSET", { assetId, result: cachedResult, cacheHit: true });
        if (attempts >= 3) {
          defects.push({ kind: "MATH_ASSET_REPEATED", detail: "identical exact math request repeated after a cached result" });
          finalStatus = "WITHHELD";
          break;
        }
        continue;
      }
      const result: any = await ports.mathAsset({ assetId, input: action.input });
      mathAssetCache.set(assetKey, result);
      observations.push(result);
      observeReadOnlyRepeat(`math:${assetKey}`);
      sessionLog.append("MATH_ASSET", { assetId, result, cacheHit: false });
      if (result?.outcome === "OUTCOME_UNKNOWN") {
        outcomeUnknown = true;
        finalStatus = "WITHHELD";
        break;
      }
      if (result?.status === "ERROR" || result?.error) {
        defects.push({ kind: "MATH_ASSET_ERROR", detail: String(result?.error ?? result?.status) });
      } else if (result && typeof result === "object" && Object.keys(result).length > 0) {
        mathEvidenceReady = true;
        if (planStepIndex < planSteps.length
          && /zygos_math_asset|math_asset|solve|equation/iu.test(planSteps[planStepIndex]!)) {
          planStepIndex += 1;
        }
      }
      continue;
    }
    if (action.action === "precheck") {
      if (prechecks >= budget.maxPrechecks) {
        defects.push({ kind: "BUDGET_OVERRUN", detail: "precheck budget exhausted" });
        break;
      }
      const pitch = Math.round(Number(action.pitch ?? 45));
      const yaw = Math.round(Number(action.yaw ?? 0));
      const rawTarget = action.target_xyz ?? action.target;
      let targetXyz: readonly number[] | null = null;
      if (Array.isArray(rawTarget)) {
        targetXyz = rawTarget;
      } else if (typeof rawTarget === "string") {
        const matches = initialScene.filter((row: any) => row?.object_id === rawTarget || row?.name === rawTarget);
        if (matches.length === 1 && Array.isArray(matches[0]?.xyz)) {
          targetXyz = matches[0].xyz;
        }
      }
      if (targetXyz === null || targetXyz.length !== 3
        || targetXyz.some((value) => typeof value !== "number" || !Number.isFinite(value))) {
        defects.push({ kind: "INVALID_PRECHECK_TARGET", detail: "precheck needs numeric xyz or one unique observed object name" });
        observations.push({ error: "invalid_precheck_target", hint: "Use target_xyz=[x,y,z] or one exact object_id from initialScene; locate it again before grasping." });
        continue;
      }
      const key = JSON.stringify([action.arm, targetXyz, pitch, yaw]);
      const admission = effectGate.admit(key, action);
      const cacheHit = admission.status === "CACHED";
      let result = admission.receipt;
      if (!cacheHit) {
        result = await ports.precheck({ sessionId, arm: action.arm, target_xyz: targetXyz, pitch, yaw });
        const outcome = (result as any)?.outcome
          ?? ((result as any)?.error || (result as any)?.isError ? "ERROR" : "COMPLETE");
        effectGate.settle(key, outcome, result, action);
        if (outcome === "OUTCOME_UNKNOWN") {
          outcomeUnknown = true;
          finalStatus = "WITHHELD";
        }
      }
      if (cacheHit) {
        result = {
          ...(result as any), cacheHit: true,
          hint: "This exact precheck is already cleared. Do not repeat it; the next action is a cell for the same arm and waypoint.",
        };
      }
      prechecks += 1;
      lastPrecheckCleared = (result as any)?.reachable === true
        && (result as any)?.collides === false
        && !(result as any)?.error
        && (result as any)?.outcome !== "OUTCOME_UNKNOWN";
      if (lastPrecheckCleared && planStepIndex < planSteps.length
        && !/robo\.|move_to|set_gripper|home|locate|cell/iu.test(planSteps[planStepIndex]!)) {
        planStepIndex += 1;
      }
      if (lastPrecheckCleared && !clearedPrechecks.some((item) =>
        JSON.stringify([item.arm, item.target_xyz, item.pitch, item.yaw]) === key)) {
        clearedPrechecks.push({ arm: action.arm ?? "", target_xyz: [...targetXyz], pitch, yaw });
      }
      observations.push(result);
      observeReadOnlyRepeat(`precheck:${key}`);
      sessionLog.append("KINEMATIC_CHECK", {
        arm: action.arm ?? "",
        target_xyz: targetXyz,
        reachable: (result as any)?.reachable === true,
        collides: (result as any)?.collides === true,
        violations: (result as any)?.violations ?? [],
        cacheHit,
      });
      defects.push(...evaluateEmbodiedClosureDefects(null, [result as any]));
      continue;
    }
    if (action.action === "cell") {
      if (effectGate.locked()) {
        // R-3: after OUTCOME_UNKNOWN no stateful dispatch is ever replayed.
        continue;
      }
      if (contract.goalKind === "MATH_EMBODIED_HYBRID" && !mathEvidenceReady) {
        if (!defects.some((defect) => defect.kind === "MATH_EVIDENCE_REQUIRED")) {
          defects.push({ kind: "MATH_EVIDENCE_REQUIRED", detail: "physical cells require successful exact math evidence" });
        }
        observations.push({
          error: "math_evidence_required",
          hint: "Call math_asset first and use its exact answer to select the target; no physical cell was executed.",
        });
        continue;
      }
      if (cells >= budget.maxCells) {
        defects.push({ kind: "BUDGET_OVERRUN", detail: "cell budget exhausted" });
        break;
      }
      const missingCellCode = typeof action.code !== "string" || action.code.trim().length === 0;
      if (missingCellCode
        || new TextEncoder().encode(action.code as string).length > 1200) {
        defects.push({ kind: "SANDBOX_POLICY_VIOLATION", detail: "cell code must be non-empty and at most 1200 UTF-8 bytes" });
        observations.push(missingCellCode ? {
          error: "cell_code_required",
          hint: "Every cell action needs a non-empty code string containing Python robo calls. operations[] is only a receipt; do not emit it instead of code.",
        } : {
          error: "invalid_cell", hint: "Split the action into atomic cells of at most 1200 UTF-8 bytes.",
        });
        continue;
      }
      const code = action.code as string;
      if (cellHistory.at(-1) === code) {
        duplicateCellAttempts += 1;
        sessionLog.append("CELL_DUPLICATE_REJECTED", { attempt: duplicateCellAttempts });
        observations.push({
          error: "duplicate_cell_no_progress",
          hint: "The identical cell was already executed. Output a DISTINCT cell that uses move_to/set_gripper to advance the observed target, or verify/unsolved; do not repeat locate/print. If the previous move returned segment_required, use operations[].summary.next_waypoint_xyz as the next single move_to target instead of repeating the long target.",
        });
        if (duplicateCellAttempts >= 2) {
          defects.push({ kind: "SANDBOX_POLICY_VIOLATION", detail: "repeated cell made no distinct progress" });
          finalStatus = "WITHHELD";
        }
        continue;
      }
      duplicateCellAttempts = 0;
      const admission = effectGate.admit(`cell-${cells + 1}`, action);
      if (admission.status === "CACHED") throw new Error("physical cells must never be cached");
      const defectsBefore = [...defects];
      const result: any = await ports.executeCell({
        sessionId,
        code,
        ...(options.taskFamily ? { taskFamily: options.taskFamily } : {}),
        ...(options.seed !== undefined ? { seed: options.seed } : {}),
      });
      cells += 1;
      readOnlyRepeatKey = null;
      readOnlyRepeatStreak = 0;
      lastPrecheckCleared = false;
      lastCellEnvSteps = typeof result?.env_steps === "number" ? result.env_steps : null;
      consecutiveVerifies = 0;
      cellHistory.push(code);
      const cellOutcome = result?.outcome
        ?? (result?.error || result?.isError || result?.exception || result?.refused ? "ERROR" : "COMPLETE");
      effectGate.settle(`cell-${cells}`, cellOutcome, result, action);
      if (typeof result?.backend_tier === "string") backendTier = result.backend_tier;
      const importRoboRejected = Array.isArray(result?.sandbox_flags)
        && result.sandbox_flags.includes("import:robo");
      const observation = importRoboRejected ? {
        ...result,
        hint: "ImportError: robo is already injected. Remove the import statement and submit a DISTINCT cell using robo.* directly; no import is needed.",
      } : lastCellEnvSteps === 0 ? {
        ...result,
        hint: "No environment steps occurred and no physical state changed. Do not repeat this cell; use a distinct move_to/set_gripper action to advance, or verify if already complete.",
      } : result;
      const gripperRows = observation?.gripper_state && typeof observation.gripper_state === "object"
        ? Object.values(observation.gripper_state) as any[] : [];
      if (gripperRows.some((row) => typeof row?.holding === "string" && row.holding.length > 0)) {
        graspEvidenceSeen = true;
        releaseObserved = false;
      } else if (graspEvidenceSeen && gripperRows.length > 0
        && gripperRows.every((row) => row?.holding === null || row?.holding === undefined)) {
        releaseObserved = true;
      }
      const operations = Array.isArray(observation?.operations) ? observation.operations : [];
      updateMotionProgress(observation);
      const operationFailed = operations.some((op: any) =>
        op?.ok === false || op?.outcome === "OUTCOME_UNKNOWN"
        || op?.summary?.ok === false || op?.summary?.collides === true
        || (op?.tool === "locate" && (op?.summary?.found === false || op?.summary?.ambiguous === true))
        || (op?.tool === "set_gripper" && op?.kwargs?.cmd === "close" && !op?.summary?.holding));
      if (operations.length > 0 && observation?.operations_truncated !== true
        && !result?.exception && !result?.refused && result?.outcome !== "OUTCOME_UNKNOWN"
        && !operationFailed && planStepIndex < planSteps.length) {
        planStepIndex += 1;
      }
      observations.push(observation);
      sessionLog.append("PYTHON_CELL", {
        cellIndex: cells,
        codeChars: [...code].length,
        codeBytes: new TextEncoder().encode(code).length,
        stdout: String(result?.stdout ?? "").slice(0, 512),
        stderr: String(result?.stderr ?? "").slice(0, 256),
        exception: result?.exception ?? null,
        refused: result?.refused ?? null,
        envSteps: result?.env_steps ?? 0,
        primitiveCalls: result?.primitive_calls ?? 0,
        outcome: result?.outcome ?? null,
        sandboxFlags: result?.sandbox_flags ?? [],
      });
      sessionLog.append("MOTION_RECEIPT", {
        cellIndex: cells,
        outcome: result?.outcome ?? null,
        solved: result?.solved === true,
        ...(typeof result?.arms_homed === "boolean" ? { armsHomed: result.arms_homed } : {}),
      });
      defects.push(...evaluateEmbodiedClosureDefects(null, [result]));
      if (action.repair) {
        const childDefects = defects.filter((defect) => !defectsBefore.includes(defect));
        const hazardVerdict = repairGate.check(defectsBefore, childDefects, action.repair);
        if (!hazardVerdict.admitted) {
          defects.push({ kind: "REPAIR_HAZARD_REJECTED", detail: hazardVerdict.reason });
          finalStatus = "WITHHELD";
          break;
        }
      }
      if (result?.outcome === "OUTCOME_UNKNOWN") {
        outcomeUnknown = true;
        break;
      }
      continue;
    }
    if (action.action === "verify") {
      verification = await ports.verifyScene({ sessionId, obligationIds: EMBODIED_OBLIGATION });
      consecutiveVerifies += 1;
      releaseObserved = false;
      readOnlyRepeatKey = null;
      readOnlyRepeatStreak = 0;
      observations.push(verification);
      if (verification?.outcome === "OUTCOME_UNKNOWN") {
        outcomeUnknown = true;
        finalStatus = "WITHHELD";
        break;
      }
      continue;
    }
    if (action.action === "finish") {
      verification = await ports.verifyScene({ sessionId, obligationIds: EMBODIED_OBLIGATION });
      if (typeof verification?.backend_tier === "string") backendTier = verification.backend_tier;
      const open = openObligationsOf(verification);
      if (verification?.outcome === "OUTCOME_UNKNOWN") {
        outcomeUnknown = true;
        finalStatus = "WITHHELD";
      } else if (open.length === 0 && verification?.judge?.solved === true) {
        finalStatus = "SOLVED";
      } else {
        finalStatus = "WITHHELD";
        verification = { ...verification, open_obligations: open };
      }
      break;
    }
    if (action.action === "unsolved") {
      finalStatus = "WITHHELD";
      break;
    }
    defects.push({ kind: "SANDBOX_POLICY_VIOLATION", detail: `unknown executor action: ${String((action as any).action)}` });
    break;
  }
  if (finalStatus === null && turns >= maxTurns) {
    defects.push({ kind: "BUDGET_OVERRUN", detail: "executor turn budget exhausted" });
  }

  const open = verification ? openObligationsOf(verification) : [...EMBODIED_OBLIGATION];
  if (finalStatus === "SOLVED" && options.distillOnSuccess) {
    const taskFamily = options.taskFamily ?? contract.goalKind.toLowerCase();
    const skillName = options.distillSkillName ?? `${taskFamily.replace(/[^A-Za-z0-9_-]/gu, "_")}_rsi`;
    const distilled: any = await ports.distillSkill({
      sessionId,
      taskFamily,
      skillName,
      ...(options.distillProvenance ? { provenance: options.distillProvenance } : {}),
    });
    sessionLog.append("RSI_DISTILL", { admitted: distilled?.admitted === true, skill: distilled?.skill_sha256 ?? null });
    if (distilled?.outcome === "OUTCOME_UNKNOWN") {
      outcomeUnknown = true;
      finalStatus = "WITHHELD";
    }
  }
  const status: "SOLVED" | "WITHHELD" = finalStatus === "SOLVED"
    && !outcomeUnknown && open.length === 0 && verification?.judge?.solved === true
    ? "SOLVED"
    : "WITHHELD";
  sessionLog.append("FINAL", { status, openObligations: open, outcomeUnknown });
  return {
    status,
    strictAcceptance: status === "SOLVED" ? "PERFORMED" : "NOT_PERFORMED",
    openObligations: open,
    defects,
    cells,
    prechecks,
    r0Revisions,
    outcomeUnknown,
    backendTier,
    cellHistory: [...cellHistory],
    sessionLog,
  };
}
