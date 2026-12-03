import type { RunEventEnvelope } from "../reduceRun";
import type { PythonCellView } from "../../features/workspace/components/PythonCellConsole";
import type { CameraFrame, TrajectoryPoint } from "../../features/workspace/components/RobotViewportPanel";

/**
 * Project the real embodied SessionLog events (v1.5) into the cockpit view
 * models.  Nothing here fabricates motion or success: the view is a pure
 * projection of what the trusted Host actually recorded (R-4).
 */
export interface EmbodiedViewModel {
  readonly hasEmbodied: boolean;
  readonly cells: readonly PythonCellView[];
  readonly trajectory: readonly TrajectoryPoint[];
  readonly collisionViolations: readonly string[];
  readonly armsHomed: boolean | null;
  readonly frames: readonly CameraFrame[];
  readonly prechecks: number;
  readonly rsiReused: string | null;
  readonly backendTier: string | null;
  readonly r0Verdicts: readonly { role: string; verdict: string }[];
}

const EMBODIED_R0_ROLES = new Set([
  "SCENE_GROUNDING",
  "KINEMATIC_SAFETY",
  "SKILL_MCP_COVERAGE",
]);

export function projectEmbodiedView(events: readonly RunEventEnvelope[]): EmbodiedViewModel {
  const cells: PythonCellView[] = [];
  const trajectory: TrajectoryPoint[] = [];
  const violations = new Set<string>();
  const frames: CameraFrame[] = [];
  const r0Verdicts: { role: string; verdict: string }[] = [];
  let armsHomed: boolean | null = null;
  let prechecks = 0;
  let rsiReused: string | null = null;
  let backendTier: string | null = null;
  let hasEmbodied = false;

  for (const ev of events) {
    const kind = ev.kind ?? ev.type ?? "";
    const data = ((ev.payload ?? ev.data ?? {}) as Record<string, unknown>);
    if (kind === "PYTHON_CELL") {
      hasEmbodied = true;
      const tier = (data.backend_tier ?? data.backendTier) as string | undefined;
      if (tier) backendTier = tier;  // measured tier reported by the Host (Stage 1)
      cells.push({
        index: Number(data.cellIndex ?? data.cell_index ?? cells.length + 1),
        code: String(data.code ?? ""),
        stdout: data.stdout as string | undefined,
        stderr: data.stderr as string | undefined,
        exception: (data.exception as string | null) ?? null,
        refused: (data.refused as string | null) ?? null,
        sandboxFlags: (data.sandboxFlags ?? data.sandbox_flags ?? []) as string[],
        primitiveCalls: Number(data.primitiveCalls ?? data.primitive_calls ?? 0),
        envSteps: Number(data.envSteps ?? data.env_steps ?? 0),
        outcome: (data.outcome as string | null) ?? null,
        imagesRequested: (data.images as string[]) ?? [],
      });
      if (data.refused) violations.add(String(data.refused));
      if (data.outcome === "OUTCOME_UNKNOWN") violations.add("OUTCOME_UNKNOWN");
    } else if (kind === "KINEMATIC_CHECK") {
      hasEmbodied = true;
      prechecks += 1;
      if (data.collides === true) violations.add(`collision:${String(data.arm ?? "")}`);
      for (const v of (data.violations as string[] | undefined) ?? []) violations.add(v);
      const target = data.target_xyz as number[] | undefined;
      if (target && target.length === 3) {
        trajectory.push({ x: target[0]!, y: target[1]!, z: target[2]! });
      }
    } else if (kind === "MOTION_RECEIPT") {
      hasEmbodied = true;
      if (data.outcome === "OUTCOME_UNKNOWN") violations.add("OUTCOME_UNKNOWN");
      if (typeof data.arms_homed === "boolean") armsHomed = data.arms_homed;
      if (typeof data.armsHomed === "boolean") armsHomed = data.armsHomed;
    } else if (kind === "PERCEPTION_FRAME") {
      hasEmbodied = true;
      frames.push({ camera: String(data.camera ?? "cam_head"), sha256: data.sha256 as string | undefined });
    } else if (kind === "RSI_DISTILL" || kind === "RSI_REUSE") {
      hasEmbodied = true;
      rsiReused = String(data.skill ?? data.skill_name ?? data.rsi_reused ?? "") || null;
    } else if (kind === "R0_REVIEW") {
      const role = String(data.role ?? "");
      if (EMBODIED_R0_ROLES.has(role)) {
        hasEmbodied = true;
        r0Verdicts.push({ role, verdict: String(data.verdict ?? "") });
      }
    }
  }

  return {
    hasEmbodied, cells, trajectory, collisionViolations: [...violations],
    armsHomed, frames, prechecks, rsiReused, backendTier, r0Verdicts,
  };
}
