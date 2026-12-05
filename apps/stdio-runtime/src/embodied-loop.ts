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
  generate(request: { role: string; prompt: string; context: unknown }): Promise<{ text: string }> | { text: string };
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
      "Layout facts: digit blocks 0-9 scattered; the answer slot is at (0.05, 0.0, 0.805). " +
      "The equation is shown in the task instruction; compute the exact answer (use the " +
      "zygos_math_asset tool if helpful), then pick_place the correct digit into the slot, " +
      "home('both'), verify and finish."
    );
  }
  return "Complete the task with pitch=45 motions, home('both'), verify and finish.";
}

const EMBODIED_PLANNER_PROMPT =
  "You are the M1 task-contract planner for a dual-arm tabletop robot. " +
  "Produce a concise plan that is IMMEDIATELY executable and passes a strict safety review. " +
  "Assign left/right arms explicitly per step (no placeholders); run robo.locate(target) " +
  "immediately before each grasp and refine or use wrist cameras on occlusion/ambiguity; " +
  "precede motion with embodied_kinematic_precheck (pitch=45); confirm set_gripper('close') " +
  "holding != None; finish with robo.home('both') and embodied_verify_scene.";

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

  // M1: compile the embodied obligation DAG + initial read-only observation.
  let contract: EmbodiedContractView = EmbodiedDomainPlugin.compileContract(problem) as EmbodiedContractView;
  sessionLog.append("CONTRACT", { domain: "embodied", goalKind: contract.goalKind, obligations: [...contract.obligations], version: 1 });
  const layoutContract = layoutHintFor(options.taskFamily);
  const initObs: any = await ports.observe({
    sessionId,
    ...(options.taskFamily ? { taskFamily: options.taskFamily } : {}),
    ...(options.seed !== undefined ? { seed: options.seed } : {}),
    includeImages: false,
  });
  const initialScene = Array.isArray(initObs?.scene_summary) ? initObs.scene_summary : [];
  const backendProfile = initObs?.backend_profile ?? {};
  const armConstraint = backendProfile.arm_mode === "single"
    ? "This is a SINGLE Franka arm: always use arm='left'; home('both') folds to the initial pose."
    : "Dual-arm ARX-X5: assign arm='left'|'right' per motion; home('both').";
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

  const initialPlanReply = await ports.generate({
    role: "planner",
    prompt: `${EMBODIED_PLANNER_PROMPT}\n\n${layoutContract}`,
    context: { contract, layoutContract, initialScene, revision: 0 },
  });
  let planText = initialPlanReply.text ?? "";
  sessionLog.append("M1_PLAN", { chars: planText.length });

  // R0: the shared bounded three-role panel, not a hand-written bare loop.
  const rolePrompts = EmbodiedDomainPlugin.buildR0RolePrompts(contract);
  const maxRevisions = options.maxR0Revisions ?? 1;
  const r0Panel = new CoreR0PanelSession({
    roles: Object.keys(rolePrompts), parse: parseR0Verdict, maxRevisions,
  });
  for (;;) {
    const revision = r0Panel.revision();
    const outcome = await r0Panel.reviewRound(async (role: string, rev: number) => {
      const reply = await ports.generate({
        role,
        prompt: rolePrompts[role]!.prompt,
        context: { contract, plan: planText, layoutContract, initialScene, revision: rev, backendProfile },
      });
      sessionLog.append("R0_REVIEW", { role, verdict: parseR0Verdict(reply.text), revision: rev });
      return reply.text;
    });
    r0Revisions = revision;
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
    const revisedReply = await ports.generate({
      role: "planner",
      prompt:
        `${EMBODIED_PLANNER_PROMPT}\n\nThe following R0 reviewer(s) raised ISSUES: ` +
        `${Object.keys(outcome.feedback).join(", ")}. Revise the plan to concretely resolve EVERY finding ` +
        `in r0Feedback while keeping passing safety controls.\n\n${layoutContract}`,
      context: { contract, previousPlan: planText, r0Feedback: outcome.feedback, layoutContract, initialScene, revision: revision + 1 },
    });
    planText = revisedReply.text ?? "";
  }

  const executorPrompt = (observations: unknown[], lastVerify: unknown) =>
    `Task: ${problem}\n${layoutContract}\nObligations: ${EMBODIED_OBLIGATION.join(",")}\n` +
    `Budget: cells ${cells}/${budget.maxCells}, prechecks ${prechecks}/${budget.maxPrechecks}\n` +
    `Recent observations: ${JSON.stringify(observations.slice(-4))}\n` +
    `Last verify digest: ${JSON.stringify(lastVerify)}\n` +
    `Answer with one JSON action per turn — a SINGLE compact JSON object, no markdown fences, no prose: {"action":"precheck"|"cell"|"verify"|"finish"|"unsolved"|"math_asset", ...}. ` +
    `${armConstraint} ` +
    `ATOMIC SHORT CELLS: one cell performs exactly ONE sub-stage (locate/approach, grasp+lift, carry+release, home); ` +
    `code < 600 chars and wall time < 12 s; never put a whole pick-place sequence into one cell. ` +
    `For math_equation tasks use action="math_asset" with assetId="solve_linear" and input={a,b,c}; ` +
    `its result is computational evidence only and never closes physical obligations. ` +
    `Keep each cell's code under 1200 characters (split long tasks across multiple cells). ` +
    `If lastVerify.solved is true and lastVerify.open_obligations is empty, DO NOT call verify again — ` +
    `immediately output {"action":"finish","status":"success"}. ` +
    `If two consecutive verify calls still return open obligations, issue a repair cell or precheck ` +
    `that changes a physical variable instead of repeating verify. ` +
    `Real-physics routine: open the gripper before approaching; approach via a waypoint 10 cm above ` +
    `the target; for placement hover 3 cm above the target then open to release; after release ` +
    `retreat vertically 10 cm before any lateral motion; if a line path stalls, retry path='direct'. ` +
    `Use pitch=45 for grasp/place/transit. Repair attempts must carry repair:{witness, changedVariables[]}.`;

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
    let proposal: { text: string };
    try {
      proposal = await ports.generate({
        role: "executor",
        prompt: executorPrompt(observations, lastVerify),
        context: { contract, layoutContract, plan: planText, initialScene, cells, prechecks, last_verify: lastVerify, backendProfile },
      });
      modelSession.settleModel(modelRequestId, "COMPLETE");
    } catch (error) {
      modelSession.settleModel(modelRequestId, "ERROR");
      throw error;
    }
    const action = parseAction(proposal.text);
    if (action === null) {
      // Real VLMs occasionally emit truncated/unparseable JSON: feed the failure
      // back for a bounded retry instead of aborting on one malformed turn.
      // Still fail-closed after 3 strikes.
      parseFailures += 1;
      sessionLog.append("ACTION_PARSE_FAILED", {
        attempt: parseFailures,
        head: String(proposal.text ?? "").slice(0, 400),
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
      const result: any = await ports.mathAsset({
        assetId: action.assetId ?? "",
        input: action.input,
      });
      observations.push(result);
      sessionLog.append("MATH_ASSET", { assetId: action.assetId ?? null, result });
      if (result?.status === "ERROR" || result?.error) {
        defects.push({ kind: "MATH_ASSET_ERROR", detail: String(result?.error ?? result?.status) });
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
      const key = JSON.stringify([action.arm, action.target_xyz, pitch, yaw]);
      const admission = effectGate.admit(key, action);
      const cacheHit = admission.status === "CACHED";
      let result = admission.receipt;
      if (!cacheHit) {
        result = await ports.precheck({ sessionId, arm: action.arm, target_xyz: action.target_xyz, pitch, yaw });
        const outcome = (result as any)?.outcome
          ?? ((result as any)?.error || (result as any)?.isError ? "ERROR" : "COMPLETE");
        effectGate.settle(key, outcome, result, action);
        if (outcome === "OUTCOME_UNKNOWN") {
          outcomeUnknown = true;
          finalStatus = "WITHHELD";
        }
      }
      prechecks += 1;
      observations.push(result);
      sessionLog.append("KINEMATIC_CHECK", {
        arm: action.arm ?? "",
        target_xyz: action.target_xyz ?? null,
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
      if (cells >= budget.maxCells) {
        defects.push({ kind: "BUDGET_OVERRUN", detail: "cell budget exhausted" });
        break;
      }
      if (typeof action.code !== "string" || action.code.trim().length === 0
        || new TextEncoder().encode(action.code).length > 1200) {
        defects.push({ kind: "SANDBOX_POLICY_VIOLATION", detail: "cell code must be non-empty and at most 1200 UTF-8 bytes" });
        observations.push({ error: "invalid_cell", hint: "Split the action into atomic cells of at most 1200 UTF-8 bytes." });
        continue;
      }
      const code = action.code;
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
      consecutiveVerifies = 0;
      cellHistory.push(code);
      const cellOutcome = result?.outcome
        ?? (result?.error || result?.isError || result?.exception || result?.refused ? "ERROR" : "COMPLETE");
      effectGate.settle(`cell-${cells}`, cellOutcome, result, action);
      if (typeof result?.backend_tier === "string") backendTier = result.backend_tier;
      observations.push(result);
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
