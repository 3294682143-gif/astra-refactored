/**
 * @astra/protocol — v1.5-embodied-agentarts DTOs (Zygos-Embodied on AgentArts).
 *
 * Red lines carried by the types: four evidence tiers never upgrade (R-4),
 * stateful physical execution is never cached (R-3), and images travel only
 * as content-addressed references, never inside JSON-RPC frames.
 */

export const EMBODIED_GOAL_KIND = [
  "PICK_PLACE",
  "ALIGNMENT",
  "ASSEMBLY",
  "ARTICULATED_MANIP",
  "MULTI_STEP_CHORE",
  "MATH_EMBODIED_HYBRID",
] as const;
export type EmbodiedGoalKind = (typeof EMBODIED_GOAL_KIND)[number];

export const EMBODIED_OBLIGATION = [
  "TARGET_GROUNDED",
  "KINEMATIC_SAFE",
  "GRASP_CONFIRMED",
  "PLACEMENT_ACCURATE",
  "NO_COLLATERAL_DAMAGE",
  "ARMS_HOMED",
  "SCENE_VERIFIED",
] as const;
export type EmbodiedObligation = (typeof EMBODIED_OBLIGATION)[number];

/** The required obligation DAG order: grounding precedes motion, homing last. */
export const EMBODIED_OBLIGATION_DAG: readonly (readonly [EmbodiedObligation, EmbodiedObligation])[] = Object.freeze([
  ["TARGET_GROUNDED", "KINEMATIC_SAFE"],
  ["KINEMATIC_SAFE", "GRASP_CONFIRMED"],
  ["GRASP_CONFIRMED", "PLACEMENT_ACCURATE"],
  ["PLACEMENT_ACCURATE", "NO_COLLATERAL_DAMAGE"],
  ["NO_COLLATERAL_DAMAGE", "ARMS_HOMED"],
  ["ARMS_HOMED", "SCENE_VERIFIED"],
] as const);

export const EVIDENCE_TIER = [
  "EXACT_KINEMATIC",
  "SENSOR_VERIFIED",
  "VISUAL_ESTIMATE",
  "VLA_HEURISTIC",
] as const;
export type EvidenceTier = (typeof EVIDENCE_TIER)[number];

/** Rank for R-4: a lower (stronger) tier may never be promoted upwards. */
export function evidenceTierRank(tier: EvidenceTier): number {
  return EVIDENCE_TIER.indexOf(tier);
}

/** True when `candidate` is at least as strong as `required` (no upgrading). */
export function evidenceSatisfies(candidate: EvidenceTier, required: EvidenceTier): boolean {
  return evidenceTierRank(candidate) <= evidenceTierRank(required);
}

export const EMBODIED_CLOSURE_DEFECT = [
  "IK_UNREACHABLE",
  "TABLE_COLLISION_RISK",
  "GRASP_UNCONFIRMED",
  "PLACEMENT_OFFSET_EXCEEDED",
  "COLLATERAL_DISPLACEMENT",
  "ARMS_NOT_HOMED",
  "SANDBOX_POLICY_VIOLATION",
  "BUDGET_OVERRUN",
] as const;
export type EmbodiedClosureDefectKind = (typeof EMBODIED_CLOSURE_DEFECT)[number];

export interface EmbodiedImageRef {
  readonly frameId: string;
  readonly camera: string;
  readonly sha256: string;
  readonly resolution: string;
}

export interface EmbodiedCellRequest {
  readonly sessionId: string;
  readonly code: string;
  readonly imagesPolicy?: "on-demand" | "always" | "never";
}

export interface EmbodiedCellResult {
  readonly stdout: string;
  readonly stderr: string;
  readonly exception: string | null;
  readonly refused: string | null;
  readonly sandboxFlags: readonly string[];
  readonly primitiveCalls: number;
  readonly envSteps: number;
  /** Latched on watchdog/disconnect; replay is forbidden (R-3). */
  readonly outcome: "OUTCOME_UNKNOWN" | null;
  readonly images: readonly EmbodiedImageRef[];
  readonly solved: boolean;
}

export interface EmbodiedObligationStatus {
  readonly obligationId: EmbodiedObligation;
  readonly closed: boolean;
  readonly deviationM: number | null;
  readonly evidenceTier: EvidenceTier;
}

export interface EmbodiedBudgetPolicy {
  readonly maxCells: number;
  readonly maxPrechecks: number;
  readonly maxEnvSteps: number;
}

/** Defaults; runtime.initialize may tighten (never loosen) per session. */
export const EMBODIED_DEFAULT_BUDGET: EmbodiedBudgetPolicy = Object.freeze({
  maxCells: 24,
  maxPrechecks: 32,
  maxEnvSteps: 4000,
});

export function clampEmbodiedBudget(policy: Partial<EmbodiedBudgetPolicy>): EmbodiedBudgetPolicy {
  const clamp = (value: unknown, lo: number, hi: number, fallback: number): number => {
    const num = typeof value === "number" && Number.isFinite(value) ? Math.trunc(value) : fallback;
    return Math.min(hi, Math.max(lo, num));
  };
  return Object.freeze({
    maxCells: clamp(policy.maxCells, 1, 40, EMBODIED_DEFAULT_BUDGET.maxCells),
    maxPrechecks: clamp(policy.maxPrechecks, 0, 64, EMBODIED_DEFAULT_BUDGET.maxPrechecks),
    maxEnvSteps: clamp(policy.maxEnvSteps, 100, 20000, EMBODIED_DEFAULT_BUDGET.maxEnvSteps),
  });
}
