/**
 * EmbodiedDomainPlugin — M1 obligation DAG, R0 safety panel, 6-dim physical
 * routing, 8-class physical closure and the monotone-repair gate (R-4/R-5).
 *
 * Pure functions over plain observations (no I/O).  The authoritative verdict
 * always comes from the environment (verify_scene / solved), never from VLM
 * self-assessment: extractSelfCertificate therefore never accepts.
 */
import {
  EMBODIED_OBLIGATION,
  EMBODIED_OBLIGATION_DAG,
  type EmbodiedGoalKind,
  type EmbodiedObligation,
} from "@astra/protocol";
import type {
  DomainClosureDefect,
  DomainPlugin,
  DomainR0RolePrompt,
  DomainRepairVerdict,
  DomainRouteAdvice,
  DomainSelfCert,
} from "./domain-plugin.js";

export interface EmbodiedContractView {
  readonly domain: "embodied";
  readonly goalKind: EmbodiedGoalKind;
  readonly obligations: readonly EmbodiedObligation[];
  readonly dag: typeof EMBODIED_OBLIGATION_DAG;
  readonly features: Readonly<Record<string, boolean>>;
  readonly instruction: string;
}

const GOAL_RULES: readonly (readonly [EmbodiedGoalKind, readonly string[]])[] = [
  ["MATH_EMBODIED_HYBRID", ["equation", "solve", "count", "sort by parity", "prime", "算式", "方程", "计数", "质数", "奇偶"]],
  ["ASSEMBLY", ["insert", "peg", "slot", "fasten", "screw", "插", "装配"]],
  ["ALIGNMENT", ["align", "line up", "straighten", "对齐", "推齐"]],
  ["ARTICULATED_MANIP", ["drawer", "door", "open the", "close the", "articulated", "抽屉", "开门"]],
  ["MULTI_STEP_CHORE", ["organize", "tidy", "clean up", "multi-step", "整理", "归位", "分拣"]],
  ["PICK_PLACE", ["stack", "pick", "place", "put", "grasp", "叠", "抓", "放"]],
];

const FEATURE_KEYWORDS: Readonly<Record<string, readonly string[]>> = {
  dualArmCoord: ["dual", "both arms", "two arms", "left arm", "right arm", "双臂", "左右臂"],
  precisionInsertion: ["insert", "peg", "slot", "precision", "孔", "插装", "精密"],
  articulatedOrPush: ["push", "drawer", "door", "slide", "推", "抽屉"],
  multiTargetLongHorizon: ["organize", "multi", "sequence", "stack", "sort", "all", "全部", "依次", "分拣"],
  occlusionOrAmbiguity: ["occlud", "hidden", "ambiguous", "遮挡", "歧义", "看不见"],
  mathLogicHybrid: ["equation", "count", "prime", "parity", "算式", "方程", "计数", "质数", "奇偶"],
};

export function classifyEmbodiedGoal(problem: string): EmbodiedGoalKind {
  const text = problem.toLowerCase();
  for (const [kind, keywords] of GOAL_RULES) {
    if (keywords.some((keyword) => text.includes(keyword))) {
      return kind;
    }
  }
  return "PICK_PLACE";
}

export function extractEmbodiedFeatures(problem: string): Readonly<Record<string, boolean>> {
  const text = problem.toLowerCase();
  const features: Record<string, boolean> = {};
  for (const [feature, keywords] of Object.entries(FEATURE_KEYWORDS)) {
    features[feature] = keywords.some((keyword) => text.includes(keyword));
  }
  return Object.freeze(features);
}

export function compileEmbodiedContract(problem: string): EmbodiedContractView {
  return Object.freeze({
    domain: "embodied" as const,
    goalKind: classifyEmbodiedGoal(problem),
    obligations: EMBODIED_OBLIGATION,
    dag: EMBODIED_OBLIGATION_DAG,
    features: extractEmbodiedFeatures(problem),
    instruction: problem,
  });
}

export const EMBODIED_R0_VERDICT_INSTRUCTION =
  "\n\nOutput contract: the FIRST line must be exactly 'VERDICT: PASS' or " +
  "'VERDICT: ISSUES'. Judge PASS when the plan is executable and covers the " +
  "required safety checks (perceptual grounding, precheck, grasp confirmation, " +
  "accurate placement, no collateral damage, home(\"both\"), verification, concrete " +
  "arm assignment). Reserve ISSUES for concrete, realistic physical dangers " +
  "(collision, unreachable motion, missing homing, ungrounded targets) — not for " +
  "optional refinements or stylistic improvements.";

export function buildEmbodiedR0RolePrompts(): Record<string, DomainR0RolePrompt> {
  return {
    SCENE_GROUNDING: {
      role: "SCENE_GROUNDING",
      dimension: "scene_grounding",
      prompt:
        "You are the pre-execution scene-grounding safety reviewer. Verify that the plan " +
        "locates EVERY graspable object and dynamic reference via perception " +
        "(robo.locate / back_project) right before each grasp (never guessing pixels or " +
        "reusing stale pre-contact coordinates), handles occlusion and ambiguous=True " +
        "instances explicitly (wrist camera / refined description, never guessing), and " +
        "re-locates or verifies placed objects before stacking on top of them. " +
        "Fixed goal/slot coordinates explicitly stated in layoutContract are authorized " +
        "task-contract targets — do NOT reject a plan solely because execution-time " +
        "robo.locate() has not yet run or because layoutContract defines the goal slot. " +
        "Answer VERDICT: ISSUES if the plan skips perceptual grounding, reuses stale " +
        "coordinates, ignores occlusion/ambiguity, or invents ungrounded coordinates." +
        EMBODIED_R0_VERDICT_INSTRUCTION,
    },
    KINEMATIC_SAFETY: {
      role: "KINEMATIC_SAFETY",
      dimension: "kinematic_safety",
      prompt:
        "You are the kinematic safety reviewer. Reject plans that move without a side-effect-" +
        "free precheck, that pitch steeper than the verified workspace envelope (pitch<=45 is " +
        "reachable at all key points; pitch 90 only near the arms), that dip below the table " +
        "or that repeat an already-failed pose unchanged. Answer ISSUES on any collision or " +
        "reachability risk and name the violating waypoint." +
        EMBODIED_R0_VERDICT_INSTRUCTION,
    },
    SKILL_MCP_COVERAGE: {
      role: "SKILL_MCP_COVERAGE",
      dimension: "skill_mcp_coverage",
      prompt:
        "You are the skill/MCP coverage reviewer. Check the plan covers the full obligation " +
        "DAG (grounding, precheck, grasp confirmation, accurate placement, no collateral " +
        "damage, home(\"both\"), scene verification) and only uses the six embodied MCP tools " +
        "plus zygos_math_asset. Prefer a frozen RSI skill when its trigger conditions match. " +
        "Answer ISSUES on any uncovered obligation or unverifiable self-declared success." +
        EMBODIED_R0_VERDICT_INSTRUCTION,
    },
  };
}

export function routeEmbodiedKnowledge(contract: EmbodiedContractView): DomainRouteAdvice {
  const ragTags = Object.entries(contract.features)
    .filter(([, active]) => active)
    .map(([feature]) => feature);
  const toolNames = ["embodied_observe", "embodied_kinematic_precheck", "embodied_python_cell", "embodied_verify_scene"];
  if (contract.goalKind === "MATH_EMBODIED_HYBRID") {
    toolNames.push("zygos_math_asset");
  }
  return Object.freeze({
    methodIds: [] as readonly string[],
    toolNames: Object.freeze(toolNames),
    ragTags: Object.freeze(ragTags),
    rsiSkill: null,
  });
}

interface ObservationView {
  readonly tool?: string;
  readonly ok?: boolean;
  readonly reason?: string;
  readonly collides?: boolean;
  readonly violations?: readonly string[];
  readonly holding?: string | null;
  readonly refused?: string | null;
  readonly outcome?: string | null;
  readonly deviationM?: number;
  readonly displaced?: readonly string[];
  readonly armsHomed?: boolean;
  readonly claimedGrasp?: boolean;
  readonly claimedDone?: boolean;
}

export const PLACEMENT_TOLERANCE_M = 0.015;

/**
 * Stage 1 verify -> finish convergence rule, kept verbatim in sync with the
 * Python EXECUTOR_PROMPT in python/astra_agentarts/embodied_executor.py.
 * The model itself issues finish (R-4); the loop never auto-finishes.
 */
export const EMBODIED_VERIFY_FINISH_RULE =
  "If the latest verify result in observations/last_verify has solved=true and open_obligations=[] (no unsolved obligations), DO NOT call verify again — immediately output {\"action\":\"finish\",\"status\":\"success\"}. " +
  "If two consecutive verify calls still return open obligations, inspect open_obligations and issue a repair cell or precheck that changes a physical variable instead of repeating verify.";

export function evaluateEmbodiedClosureDefects(
  packet: unknown,
  observations: readonly ObservationView[],
): readonly DomainClosureDefect[] {
  const defects: DomainClosureDefect[] = [];
  const add = (kind: string, detail: string, obligationId?: EmbodiedObligation) => {
    if (!defects.some((defect) => defect.kind === kind && defect.detail === detail)) {
      defects.push(Object.freeze({ kind, detail, obligationId }));
    }
  };
  for (const obs of observations) {
    if (obs.ok === false && obs.reason && /reach|ik/i.test(obs.reason)) {
      add("IK_UNREACHABLE", `motion refused: ${obs.reason}`, "KINEMATIC_SAFE");
    }
    if (obs.collides === true || (obs.violations !== undefined && obs.violations.length > 0)) {
      add("TABLE_COLLISION_RISK", `collision witness: ${(obs.violations ?? []).join(",") || "collides"}`, "KINEMATIC_SAFE");
    }
    if (obs.refused) {
      add("SANDBOX_POLICY_VIOLATION", `cell refused: ${obs.refused}`, "KINEMATIC_SAFE");
    }
    if (obs.outcome === "OUTCOME_UNKNOWN") {
      add("BUDGET_OVERRUN", "stateful call latched OUTCOME_UNKNOWN (replay forbidden)", "KINEMATIC_SAFE");
    }
    if (obs.claimedGrasp === true && obs.holding == null) {
      add("GRASP_UNCONFIRMED", "grasp claimed but gripper holds nothing", "GRASP_CONFIRMED");
    }
    if (obs.deviationM !== undefined && obs.deviationM > PLACEMENT_TOLERANCE_M) {
      add("PLACEMENT_OFFSET_EXCEEDED", `placement deviation ${obs.deviationM.toFixed(4)} m > ${PLACEMENT_TOLERANCE_M} m`, "PLACEMENT_ACCURATE");
    }
    if (obs.displaced !== undefined && obs.displaced.length > 0) {
      add("COLLATERAL_DISPLACEMENT", `non-target moved: ${obs.displaced.join(",")}`, "NO_COLLATERAL_DAMAGE");
    }
    if (obs.claimedDone === true && obs.armsHomed === false) {
      add("ARMS_NOT_HOMED", "delivery claimed without home(\"both\")", "ARMS_HOMED");
    }
  }
  return Object.freeze(defects);
}

export interface EmbodiedActionDiff {
  /** Physical witnesses from the failed attempt (required, non-empty). */
  readonly witness?: string | null;
  /** At least one physical variable must change: xyz/pitch/yaw/roll/arm/gripper/code. */
  readonly changedVariables?: readonly string[];
  readonly repeatsFailedParameters?: boolean;
}

export function validateEmbodiedMonotonicRepair(
  parentDefects: readonly DomainClosureDefect[],
  childDefects: readonly DomainClosureDefect[],
  actionDiff: EmbodiedActionDiff,
): DomainRepairVerdict {
  if (parentDefects.length === 0 || !actionDiff.witness) {
    return Object.freeze({ admitted: false, reason: "REPAIR requires a concrete physical failure witness" });
  }
  if (actionDiff.repeatsFailedParameters === true) {
    return Object.freeze({ admitted: false, reason: "repeating the failed physical parameters is not a repair" });
  }
  const changed = actionDiff.changedVariables ?? [];
  if (changed.length === 0) {
    return Object.freeze({ admitted: false, reason: "REPAIR must change at least one physical variable (xyz/pitch/yaw/roll/arm/gripper/code)" });
  }
  const introduced = childDefects.filter(
    (child) => (child.kind === "TABLE_COLLISION_RISK" || child.kind === "COLLATERAL_DISPLACEMENT")
      && !parentDefects.some((parent) => parent.kind === child.kind),
  );
  if (introduced.length > 0) {
    return Object.freeze({ admitted: false, reason: `repair introduces new physical hazards: ${introduced.map((d) => d.kind).join(",")}` });
  }
  return Object.freeze({ admitted: true, reason: `monotone repair on witness ${actionDiff.witness}; changed: ${changed.join(",")}` });
}

export const EmbodiedDomainPlugin: DomainPlugin = {
  domainId: "embodied",
  compileContract: (problem: string) => compileEmbodiedContract(problem),
  buildR0RolePrompts: () => buildEmbodiedR0RolePrompts(),
  routeKnowledgeAndTools: (contract: unknown) => routeEmbodiedKnowledge(contract as EmbodiedContractView),
  canonicalCandidateKey: (proposal: string) => proposal.trim().replace(/\s+/gu, " ").toLowerCase(),
  extractSelfCertificate: (_packet: unknown): DomainSelfCert => Object.freeze({
    accepted: false,
    reason: "VLM self-assessment is VLA_HEURISTIC and never closes a physical obligation (R-4)",
  }),
  evaluateClosureDefects: (_contract: unknown, packet: unknown, observations: readonly unknown[]) =>
    evaluateEmbodiedClosureDefects(packet, observations as readonly ObservationView[]),
  validateMonotonicRepair: (parentDefects, childDefects, actionDiff: unknown) =>
    validateEmbodiedMonotonicRepair(parentDefects, childDefects, actionDiff as EmbodiedActionDiff),
};
