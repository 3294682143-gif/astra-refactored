#!/usr/bin/env python
"""Golden benchmark runner: 18 tasks x 6 families, controlled-policy execution.

Closes the "18-task full acceptance command" item from the round-18 work log.
Each task in datasets/embodied_benchmark_v1.jsonl is replayed through a
deterministic scripted policy on the Tier-1 CPU simulation via the real
EmbodiedExecutor + ZygosEmbodiedMcpService pipeline (no live LLM, no GPU).
The script never fabricates success: SOLVED requires the environment judge
and the obligation DAG to be both satisfied, otherwise the run is WITHHELD.

Evaluation boundary (P2 third-round clarification): this is a
**controlled-policy replay**, NOT a full natural-language agent evaluation.
The ScriptedPlanner replays a fixed action sequence with `r0_enabled=False`,
the target coordinates are produced by the same seed-initialised simulator
the executor will construct internally, and `prechecks=0`.  What this suite
proves is that the action primitives, the IK/geometry placement and the
authoritative environment judge close the obligation DAG on the 18 dataset
seeds.  What it does NOT prove is natural-language instruction understanding,
visual grounding, math coupling under a live planner, occlusion handling,
failure recovery, or R0 interception behaviour on these 18 tasks; those
require a separate live/planner-driven evaluation with its own metrics.

Outputs (under python/astra_web/golden_benchmark/):
  golden_runs.jsonl       one record per task
  golden_summary.json     aggregate metrics via eval_exporter.compute_metrics

Usage:
    python scripts/run_golden_benchmark.py            # full 18-task sweep
    python scripts/run_golden_benchmark.py --task A1-align-blocks-s7
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from python.astra_agentarts import eval_exporter  # noqa: E402
from python.astra_agentarts.embodied_executor import EmbodiedExecutor  # noqa: E402
from python.astra_agentarts.evaluation_compare import ScriptedPlanner  # noqa: E402
from python.astra_embodied.sim_backend_cpu import (  # noqa: E402
    BLOCK_H,
    CpuTabletopDualArmBackend,
)

#: Order in which objects must be transferred for each family.  Stacking is
#: bottom-up; align/organize/count follow the initialiser's enumeration order.
FAMILY_ORDER = {
    "stack_blocks": ("red block", "yellow block", "blue block"),
    "align_blocks": ("block 1", "block 2", "block 3"),
    "insert_peg_slot": ("peg",),
    "organize_table": ("tool 1", "tool 2", "supply 1", "supply 2"),
    "count_and_sort": ("digit 1", "digit 3", "digit 5", "digit 0", "digit 2", "digit 4"),
}

#: Arm-selection policy per family.  The initialisers in sim_backend_cpu.py
#: are deliberately laid out so that grasp and place share one side:
#:   * align_blocks / solve_equation / stack_blocks / insert_peg_slot:
#:     every target x is in the left-arm envelope (proven reachable at x≈0.10
#:     by the seed=3 alignment regression), so a single left arm suffices.
#:   * organize_table / count_and_sort: tool/odd-digit targets are on the left
#:     and supply/even-digit targets are on the right; the arm is picked by
#:     target.x to match the side the object was scattered on.
LEFT_ARM_ONLY_FAMILIES = frozenset({
    "stack_blocks", "align_blocks", "insert_peg_slot", "solve_equation",
})

#: Arm assignment follows the workspace reachability constraint documented in
#: tests/embodied/test_sim_families.py: targets with x > 0.02 m belong to the
#: right arm's envelope, the rest to the left.  Cross-region dispatch is
#: geometrically unreachable and not retried.
PICK_PLACE_TEMPLATE = """
loc = robo.locate({text!r})
assert loc.found, 'cannot locate ' + {text!r}
c = list(loc.center_xyz)
above = [c[0], c[1], c[2] + 0.10]
over = [{tx!r}, {ty!r}, {tz!r} + 0.10]
target = [{tx!r}, {ty!r}, {tz!r}]
arm = {arm!r}
assert robo.move_to(above, arm=arm, pitch=45, path='direct').ok
assert robo.move_to(c, arm=arm, pitch=45, path='direct').ok
g = robo.set_gripper(arm, 'close')
assert g.holding, 'grasp failed for ' + {text!r}
assert robo.move_to(above, arm=arm, pitch=45, path='direct').ok
assert robo.move_to(over, arm=arm, pitch=45, path='direct').ok
assert robo.move_to(target, arm=arm, pitch=45, path='direct').ok
robo.set_gripper(arm, 'open')
"""

# Tier-2 real-physics variant (Stage 6.4): the held object hangs below the TCP,
# so placing directly at the target presses it into the support and jams the
# servo. Hover just above the target, release (gravity completes the drop), then
# retreat vertically before any lateral motion (protects the placed stack).
# The second locate re-grounds at the approach pose: rolling objects (peg) or
# settle drift invalidate stale grasp coordinates on a real rigid-body scene.
# Tier-1 keeps the direct template above: its objects freeze at the release TCP,
# so a hover release would be judged off-target (TARGET_TOL=0.015).
PICK_PLACE_TEMPLATE_TIER2 = """
loc = robo.locate({text!r})
assert loc.found, 'cannot locate ' + {text!r}
c = list(loc.center_xyz)
above = [c[0], c[1], c[2] + 0.10]
over = [{tx!r}, {ty!r}, {tz!r} + 0.10]
hover = [{tx!r}, {ty!r}, {tz!r} + 0.03]
retreat = [{tx!r}, {ty!r}, {tz!r} + 0.12]
arm = {arm!r}
assert robo.move_to(above, arm=arm, pitch=45, path='direct').ok
loc = robo.locate({text!r})
assert loc.found, 'object moved before grasp: ' + {text!r}
c = list(loc.center_xyz)
above = [c[0], c[1], c[2] + 0.10]
assert robo.move_to(c, arm=arm, pitch=45, path='direct').ok
g = robo.set_gripper(arm, 'close')
assert g.holding, 'grasp failed for ' + {text!r}
assert robo.move_to(above, arm=arm, pitch=45, path='direct').ok
assert robo.move_to(over, arm=arm, pitch=45, path='direct').ok
assert robo.move_to(hover, arm=arm, pitch=45, path='direct').ok
robo.set_gripper(arm, 'open')
assert robo.move_to(retreat, arm=arm, pitch=45, path='direct').ok
"""


def _pick_place_cell(text: str, target_xyz, *, arm: str, backend_kind: str = "cpu") -> str:
    tx, ty, tz = float(target_xyz[0]), float(target_xyz[1]), float(target_xyz[2])
    template = PICK_PLACE_TEMPLATE_TIER2 if backend_kind == "mujoco" else PICK_PLACE_TEMPLATE
    return template.format(text=text, tx=tx, ty=ty, tz=tz, arm=arm)


def _arm_for(task_family: str, target_xyz) -> str:
    if task_family in LEFT_ARM_ONLY_FAMILIES:
        return "left"
    return "right" if float(target_xyz[0]) > 0.02 else "left"


def _scripted_actions(task_family: str, backend: CpuTabletopDualArmBackend,
                      backend_kind: str = "cpu") -> list[str]:
    """Build the deterministic cell sequence for one task.

    Uses the same seed-initialised backend the executor's MCP service will
    construct internally (mcp_server.py creates it from task_family+seed), so
    the literal target coordinates written into the cells match what the
    executor's environment will judge.  The CPU probe remains the coordinate
    source for BOTH tiers because the Tier-2 backend reuses the Tier-1 layout.
    """
    if task_family == "solve_equation":
        assert backend.equation is not None, "solve_equation backend must carry an equation"
        answer = backend.equation["answer"]
        order = (f"digit {answer}",)
    else:
        order = FAMILY_ORDER[task_family]

    cells = [_pick_place_cell(text, backend.targets[text].xyz,
                              arm=_arm_for(task_family, backend.targets[text].xyz),
                              backend_kind=backend_kind)
             for text in order]
    actions = [json.dumps({"action": "cell", "code": code}) for code in cells]
    actions.append(json.dumps({"action": "cell", "code": "robo.home('both')"}))
    actions.append(json.dumps({"action": "verify"}))
    actions.append(json.dumps({"action": "finish", "status": "success"}))
    return actions


def run_task(record: dict, backend_kind: str = "cpu") -> dict:
    task_family = record["task_family"]
    seed = int(record["seed"])
    instruction = record["instruction"]
    task_id = record["task_id"]

    # Probe backend only used to extract seed-deterministic targets; it is
    # closed and never stepped, so it does not affect the executor's session.
    probe = CpuTabletopDualArmBackend(task_family, seed=seed, instruction=instruction)

    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

    script = _scripted_actions(task_family, probe, backend_kind)
    planner = ScriptedPlanner(script)
    executor = EmbodiedExecutor(planner=planner,
                                service=ZygosEmbodiedMcpService(backend_kind=backend_kind),
                                r0_enabled=False,
                                dag_verify_enabled=True, rsi_reuse=False)
    result = executor.solve(instruction,
                            session_id=f"golden:{task_id}",
                            task_family=task_family, seed=seed)
    summary = eval_exporter.summarize_run(result)
    summary.update({
        "task_id": task_id,
        "task_family": task_family,
        "seed": seed,
        "backend_tier": result.backend_tier,
        "arms_homed": result.arms_homed,
        "planner_calls": len(planner.roles),
        "images_returned": result.images_returned,
        "rsi_reused": result.rsi_reused,
    })
    executor.service.close()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", help="run a single task_id instead of all 18")
    parser.add_argument("--backend", choices=("cpu", "mujoco"), default="cpu",
                        help="simulation backend: Tier-1 cpu (default) or Tier-2 mujoco")
    parser.add_argument("--out-dir", default=None,
                        help="output directory (default: golden_benchmark for cpu, "
                             "golden_benchmark/tier2_mujoco for mujoco; the Tier-1 baseline "
                             "artifacts are never overwritten by a Tier-2 sweep)")
    args = parser.parse_args()
    if args.out_dir is None:
        args.out_dir = str(ROOT / "python" / "astra_web" / "golden_benchmark"
                           / ("tier2_mujoco" if args.backend == "mujoco" else "."))

    golden = eval_exporter.load_golden_dataset(ROOT / "datasets" / "embodied_benchmark_v1.jsonl")
    if args.task:
        golden = [r for r in golden if r["task_id"] == args.task]
        if not golden:
            print(f"unknown task_id: {args.task}", file=sys.stderr)
            return 2

    runs = []
    for record in golden:
        summary = run_task(record, args.backend)
        runs.append(summary)
        flag = "OK" if summary["status"] == "SOLVED" else "!!"
        print(f"[{flag}] {summary['task_id']:26s} {summary['task_family']:16s} "
              f"status={summary['status']:8s} cells={summary['cells']:2d} "
              f"arms_homed={summary['arms_homed']} open={summary['open_obligations']}")

    metrics = eval_exporter.compute_metrics(runs)
    by_family: dict[str, dict[str, int]] = {}
    for r in runs:
        bucket = by_family.setdefault(r["task_family"], {"runs": 0, "solved": 0, "withheld": 0})
        bucket["runs"] += 1
        bucket["solved" if r["status"] == "SOLVED" else "withheld"] += 1
    metrics["by_family"] = by_family
    metrics["dataset_size"] = len(golden)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "golden_runs.jsonl").open("w", encoding="utf-8") as handle:
        for r in runs:
            handle.write(json.dumps(r, ensure_ascii=False) + "\n")
    tier_label = ("Tier-2 MuJoCo rigid-body physics" if args.backend == "mujoco"
                  else "Tier-1 CPU simulation")
    (out_dir / "golden_summary.json").write_text(
        json.dumps({"method": f"controlled-policy replay on {tier_label} (no live LLM); "
                              "NOT a natural-language agent evaluation - see script docstring "
                              "for the evaluation boundary",
                    "backend": args.backend, "metrics": metrics, "runs": runs},
                   ensure_ascii=False, indent=2),
        encoding="utf-8")

    print("\n== summary ==")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    all_solved = all(r["status"] == "SOLVED" for r in runs)
    return 0 if all_solved else 1


if __name__ == "__main__":
    sys.exit(main())
