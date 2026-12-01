"""Phase 4 offline tests: RSI zero-planner reuse + strictly paired ablation."""
from __future__ import annotations

import json

from python.astra_agentarts.embodied_executor import EmbodiedExecutor
from python.astra_agentarts.evaluation_compare import (
    CONFIGS,
    ScriptedPlanner,
    fused_script,
    run_paired_ablation,
)

TARGETS = (("red block", (0.0, 0.05, 0.785)),
           ("yellow block", (0.0, 0.05, 0.825)),
           ("blue block", (0.0, 0.05, 0.865)))


def test_rsi_reuse_solves_with_zero_planner_calls():
    # stack_blocks_v1 is already certified in rsi_skills/ (committed artifact).
    planner = ScriptedPlanner(fused_script(TARGETS))
    executor = EmbodiedExecutor(planner=planner, rsi_reuse=True)
    result = executor.solve("stack the blocks", session_id="p4-rsi", task_family="stack_blocks", seed=0)
    assert result.status == "SOLVED"
    assert result.rsi_reused and result.rsi_reused.startswith("stack_blocks")
    assert len(planner.roles) == 0, "frozen skill reuse must not call the planner"
    assert result.cells == 1
    executor.service.close()


def test_paired_ablation_valid_and_metric_contrasts(tmp_path):
    tasks = [{"task_id": "stack-s0", "task_family": "stack_blocks", "seed": 0,
              "instruction": "stack the blocks", "targets": TARGETS}]
    outcome = run_paired_ablation(tasks, out_dir=tmp_path)
    assert outcome["pairing"]["valid"] is True
    assert len(outcome["records"]) == len(CONFIGS)
    summary = outcome["configs"]
    # Tool-calling costs many more planner calls and images than cell fusion.
    assert summary["Baseline-ToolCalling"]["mean_planner_calls"] > 2 * summary["Zygos-Embodied-Full"]["mean_planner_calls"]
    assert summary["Baseline-ToolCalling"]["mean_images_returned"] > 10
    assert summary["Zygos-Embodied-Full"]["mean_images_returned"] == 0
    # RSI reuse needs zero planner calls.
    assert summary["Zygos-RSI-Distilled"]["mean_planner_calls"] == 0
    assert summary["Zygos-RSI-Distilled"]["rsi_reuse_runs"] == 1
    # Without the obligation DAG the run "succeeds" but never homes (the leak
    # the DAG prevents); the full run homes and succeeds.
    assert summary["Ablation-NoDAG"]["missed_homing_runs"] == 1
    assert summary["Zygos-Embodied-Full"]["missed_homing_runs"] == 0
    assert summary["Zygos-Embodied-Full"]["success_rate"] == 1.0
    assert (tmp_path / "embodied_summary.json").is_file()
    lines = (tmp_path / "embodied_problems.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == len(CONFIGS)
    record = json.loads(lines[0])
    assert {"task_id", "config", "seed", "planner_calls", "images_returned"} <= set(record)
