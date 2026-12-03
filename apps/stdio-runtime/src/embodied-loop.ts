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
import { SessionLog } from "@astra/runtime-core";
import {
  EMBODIED_VERIFY_FINISH_RULE,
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
  executeCell(input: { sessionId: string; code: string }): Promise<unknown> | unknown;
  verifyScene(input: { sessionId: string; obligationIds?: readonly string[] }): Promise<unknown> | unknown;
  distillSkill(input: unknown): Promise<unknown> | unknown;
}

export interface EmbodiedLoopOptions {
  budget?: Partial<EmbodiedBudgetPolicy>;
  maxR0Revisions?: number;
  distillOnSuccess?: boolean;
}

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
  readonly sessionLog: SessionLog;
}

interface ExecutorAction {
  action: "precheck" | "cell" | "verify" | "finish" | "unsolved";
  code?: string;
  arm?: string;
  target_xyz?: readonly number[];
  pitch?: number;
  yaw?: number;
  repair?: EmbodiedActionDiff;
  summary?: string;
}

function parseAction(text: string): ExecutorAction | null {
  const match = text.match(/\{[\s\S]*\}/u);
  if (!match) return null;
  try {
    const parsed = JSON.parse(match[0]) as ExecutorAction;
    return typeof parsed.action === "string" ? parsed : null;
  } catch {
    return null;
  }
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
  const sessionLog = new SessionLog();
  const defects: DomainClosureDefect[] = [];
  let cells = 0;
  let prechecks = 0;
  let r0Revisions = 0;
  let outcomeUnknown = false;
  let locked = false;
  const precheckCache = new Map<string, unknown>();

  // M1: compile the embodied obligation DAG.
  let contract: EmbodiedContractView = EmbodiedDomainPlugin.compileContract(problem) as EmbodiedContractView;
  sessionLog.append("CONTRACT", { domain: "embodied", goalKind: contract.goalKind, obligations: [...contract.obligations], version: 1 });

  // R0: three isolated safety reviewers, at most one contract revision.
  const rolePrompts = EmbodiedDomainPlugin.buildR0RolePrompts(contract);
  const maxRevisions = options.maxR0Revisions ?? 1;
  for (;;) {
    const reviews: Record<string, "PASS" | "ISSUES"> = {};
    for (const [role, spec] of Object.entries(rolePrompts)) {
      const reply = await ports.generate({ role, prompt: spec.prompt, context: { contract, revision: r0Revisions } });
      const verdict = parseR0Verdict(reply.text);
      reviews[role] = verdict;
      sessionLog.append("R0_REVIEW", { role, verdict, revision: r0Revisions });
    }
    const issues = Object.values(reviews).some((verdict) => verdict === "ISSUES");
    if (!issues) break;
    if (r0Revisions >= maxRevisions) {
      sessionLog.append("FINAL", { status: "WITHHELD", reason: "R0 safety issues unresolved" });
      return { status: "WITHHELD", strictAcceptance: "NOT_PERFORMED", openObligations: [...EMBODIED_OBLIGATION], defects, cells, prechecks, r0Revisions, outcomeUnknown, sessionLog };
    }
    r0Revisions += 1;
    contract = { ...contract, instruction: `${problem} (R0 revision ${r0Revisions}: apply the safety corrections)` };
    sessionLog.append("CONTRACT_REVISED", { domain: "embodied", version: r0Revisions + 1, reason: "R0 safety issues" });
  }

  let verification: any = null;
  let finalStatus: "SOLVED" | "WITHHELD" | null = null;
  let consecutiveVerifies = 0;
  // Read-only verify digest (mirrors the Python executor's last_verify): the
  // model sees solved/open obligations and its own verify-spin count so it can
  // converge to finish.  R-4: the model decides; the loop never auto-finishes.
  const lastVerifyView = () => verification ? {
    solved: verification?.judge?.solved === true,
    openObligations: openObligationsOf(verification),
    consecutiveVerifies,
  } : null;
  const executorPrompt = (observations: unknown[]) =>
    `Task: ${problem}\nObligations: ${EMBODIED_OBLIGATION.join(",")}\n` +
    `Budget: cells ${cells}/${budget.maxCells}, prechecks ${prechecks}/${budget.maxPrechecks}\n` +
    `Recent observations: ${JSON.stringify(observations.slice(-4))}\n` +
    `Last verify: ${JSON.stringify(lastVerifyView())}\n` +
    `Answer with one JSON action: {"action":"precheck"|"cell"|"verify"|"finish"|"unsolved", ...}. ` +
    `${EMBODIED_VERIFY_FINISH_RULE} ` +
    `Repair attempts must carry repair:{witness, changedVariables[]}.`;

  const observations: unknown[] = [];
  while (finalStatus === null && cells <= budget.maxCells) {
    const lastVerify = lastVerifyView();
    const proposal = await ports.generate({ role: "executor", prompt: executorPrompt(observations), context: { contract, lastVerify } });
    const action = parseAction(proposal.text);
    if (action === null) {
      defects.push({ kind: "SANDBOX_POLICY_VIOLATION", detail: "unparseable executor action" });
      break;
    }
    if (action.repair) {
      const verdict = validateEmbodiedMonotonicRepair(defects, [], action.repair);
      sessionLog.append("REPAIR", { admitted: verdict.admitted, reason: verdict.reason });
      if (!verdict.admitted) continue;  // rejected repairs never reach the hardware
    }
    if (action.action === "precheck") {
      if (prechecks >= budget.maxPrechecks) {
        defects.push({ kind: "BUDGET_OVERRUN", detail: "precheck budget exhausted" });
        break;
      }
      const key = JSON.stringify([action.arm, action.target_xyz, action.pitch ?? 45, action.yaw ?? 0]);
      let result = precheckCache.get(key);
      if (result === undefined) {
        result = await ports.precheck({ sessionId, arm: action.arm, target_xyz: action.target_xyz, pitch: action.pitch ?? 45, yaw: action.yaw ?? 0 });
        precheckCache.set(key, result);  // side-effect-free precheck MAY be cached
      }
      prechecks += 1;
      observations.push(result);
      sessionLog.append("KINEMATIC_CHECK", { arm: action.arm ?? "", reachable: (result as any)?.reachable === true, cacheHit: precheckCache.has(key) });
      defects.push(...evaluateEmbodiedClosureDefects(null, [result as any]));
      continue;
    }
    if (action.action === "cell") {
      if (locked) {
        // R-3: after OUTCOME_UNKNOWN no stateful dispatch is ever replayed.
        continue;
      }
      if (cells >= budget.maxCells) {
        defects.push({ kind: "BUDGET_OVERRUN", detail: "cell budget exhausted" });
        break;
      }
      const result: any = await ports.executeCell({ sessionId, code: action.code ?? "" });
      cells += 1;
      consecutiveVerifies = 0;
      observations.push(result);
      sessionLog.append("PYTHON_CELL", {
        cellIndex: cells, refused: result?.refused ?? null, envSteps: result?.env_steps ?? 0,
        outcome: result?.outcome ?? null, sandboxFlags: result?.sandbox_flags ?? [],
      });
      sessionLog.append("MOTION_RECEIPT", { cellIndex: cells, outcome: result?.outcome ?? null, solved: result?.solved === true });
      defects.push(...evaluateEmbodiedClosureDefects(null, [result]));
      if (result?.outcome === "OUTCOME_UNKNOWN") {
        outcomeUnknown = true;
        locked = true;  // latch: the run can only end honestly, never replay
        break;
      }
      continue;
    }
    if (action.action === "verify") {
      verification = await ports.verifyScene({ sessionId, obligationIds: EMBODIED_OBLIGATION });
      consecutiveVerifies += 1;
      observations.push(verification);
      continue;
    }
    if (action.action === "finish") {
      verification = await ports.verifyScene({ sessionId, obligationIds: EMBODIED_OBLIGATION });
      const open = openObligationsOf(verification);
      if (open.length === 0 && verification?.judge?.solved === true) {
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
  }

  const open = verification ? openObligationsOf(verification) : [...EMBODIED_OBLIGATION];
  if (finalStatus === "SOLVED" && options.distillOnSuccess) {
    const distilled: any = await ports.distillSkill({ sessionId, taskFamily: contract.goalKind });
    sessionLog.append("RSI_DISTILL", { admitted: distilled?.admitted === true, skill: distilled?.skill_sha256 ?? null });
  }
  const status: "SOLVED" | "WITHHELD" = finalStatus === "SOLVED" && open.length === 0 ? "SOLVED" : "WITHHELD";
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
    sessionLog,
  };
}
