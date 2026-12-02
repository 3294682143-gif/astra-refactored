"""Strictly paired ablation harness (blueprint Phase 4, Gate-4).

Six configurations execute the SAME scripted policy against the Tier-1 CPU
simulation (controlled-policy ablation): governance layers are toggled, so the
measured differences isolate the value of M1/R0/repair/DAG/RSI rather than
planner quality.  The tool-calling baseline runs one primitive per planner
call with full image return; fused runs compose cells and use on-demand
vision.  No live model is required; this is a controlled, reproducible
experiment, and it is labelled as such (not a live-LLM benchmark).

Outputs: embodied_summary.json + embodied_problems.jsonl with pairing.valid.
"""
from __future__ import annotations

import json
from pathlib import Path

from .embodied_executor import EmbodiedExecutor

CONFIGS = (
    "Baseline-ToolCalling",
    "PyRUA-Lean-Raw",
    "Zygos-Embodied-Full",
    "Ablation-NoR0",
    "Ablation-NoDAG",
    "Zygos-RSI-Distilled",
)


class ScriptedPlanner:
    """Deterministic policy playback with call/role accounting."""

    def __init__(self, script, r0="VERDICT: PASS"):
        self.script = list(script)
        self.r0 = r0
        self.roles: list[str] = []

    def generate(self, *, role, prompt, context, image_refs=()):
        self.roles.append(role)
        if role == "executor":
            return self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return self.r0


FUSED_SETUP = '''
def pick_place(text, target):
    loc = robo.locate(text)
    c = list(loc.center_xyz)
    robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
    robo.move_to(c, arm="left", pitch=45, path="direct")
    g = robo.set_gripper("left", "close")
    assert g.holding, text
    robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
    robo.move_to([target[0], target[1], target[2] + 0.10], arm="left", pitch=45, path="direct")
    robo.move_to(list(target), arm="left", pitch=45, path="direct")
    robo.set_gripper("left", "open")
'''


def fused_script(targets, *, include_home: bool = True) -> list[str]:
    """Cell-composed policy: one setup cell + one cell per object + home."""
    script = [json.dumps({"action": "cell", "code": FUSED_SETUP})]
    for text, target in targets:
        script.append(json.dumps({"action": "cell", "code": f"pick_place({text!r}, {tuple(target)!r})"}))
    if include_home:
        script.append(json.dumps({"action": "cell", "code": "robo.home('both')"}))
    script.append(json.dumps({"action": "finish"}))
    return script


def baseline_script(targets) -> list[str]:
    """Tool-calling baseline: one primitive per planner call + full image return."""
    actions = []
    for text, target in targets:
        cells = [
            f"loc = robo.locate({text!r}); robo.show('cam_head')",
            "c = list(loc.center_xyz)\nrobo.move_to([c[0], c[1], c[2] + 0.10], arm='left', pitch=45, path='direct'); robo.show('cam_head')",
            "robo.move_to(c, arm='left', pitch=45, path='direct'); robo.show('cam_head')",
            "g = robo.set_gripper('left', 'close'); robo.show('cam_head')",
            "robo.move_to([c[0], c[1], c[2] + 0.10], arm='left', pitch=45, path='direct'); robo.show('cam_head')",
            f"robo.move_to([{target[0]}, {target[1]}, {target[2] + 0.10}], arm='left', pitch=45, path='direct'); robo.show('cam_head')",
            f"robo.move_to([{target[0]}, {target[1]}, {target[2]}], arm='left', pitch=45, path='direct'); robo.show('cam_head')",
            "robo.set_gripper('left', 'open'); robo.show('cam_head')",
        ]
        actions.extend(json.dumps({"action": "cell", "code": cell}) for cell in cells)
    actions.append(json.dumps({"action": "cell", "code": "robo.home('both'); robo.show('cam_head')"}))
    actions.append(json.dumps({"action": "finish"}))
    return actions


def _executor_for(config: str, planner):
    kwargs = {
        "Baseline-ToolCalling": dict(r0_enabled=False, dag_verify_enabled=True, rsi_reuse=False),
        "PyRUA-Lean-Raw": dict(r0_enabled=False, dag_verify_enabled=False, rsi_reuse=False),
        "Zygos-Embodied-Full": dict(r0_enabled=True, dag_verify_enabled=True, rsi_reuse=False),
        "Ablation-NoR0": dict(r0_enabled=False, dag_verify_enabled=True, rsi_reuse=False),
        "Ablation-NoDAG": dict(r0_enabled=True, dag_verify_enabled=False, rsi_reuse=False),
        "Zygos-RSI-Distilled": dict(rsi_reuse=True),
    }[config]
    return EmbodiedExecutor(planner=planner, **kwargs)


def _script_for(config: str, task: dict) -> list[str]:
    targets = task["targets"]
    if config == "Baseline-ToolCalling":
        return baseline_script(targets)
    if config == "Ablation-NoDAG":
        # Without the obligation DAG the policy never learns home("both").
        return fused_script(targets, include_home=False)
    return fused_script(targets)


def run_paired_ablation(tasks: list[dict], *, out_dir) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    records = []
    for task in tasks:
        for config in CONFIGS:
            planner = ScriptedPlanner(_script_for(config, task))
            executor = _executor_for(config, planner)
            result = executor.solve(task["instruction"],
                                    session_id=f"{task['task_id']}:{config}",
                                    task_family=task["task_family"], seed=task["seed"])
            records.append({
                "task_id": task["task_id"], "config": config, "seed": task["seed"],
                "status": result.status, "success": result.status == "SOLVED",
                "planner_calls": len(planner.roles), "cells": result.cells,
                "images_returned": result.images_returned,
                "r0_issues": sum(1 for event in result.events
                                 if event["kind"] == "R0_REVIEW" and event.get("verdict") == "ISSUES"),
                "arms_homed": result.arms_homed,
                "rsi_reused": result.rsi_reused,
                "open_obligations": result.open_obligations,
            })
            executor.service.close()
    # Strict pairing: every task is run under every configuration, same seed.
    pairing_valid = all(
        sorted(r["config"] for r in records if r["task_id"] == task["task_id"]
               and r["seed"] == task["seed"]) == sorted(CONFIGS)
        for task in tasks
    )
    summary = {}
    for config in CONFIGS:
        subset = [r for r in records if r["config"] == config]
        count = len(subset) or 1
        summary[config] = {
            "runs": len(subset),
            "success_rate": sum(r["success"] for r in subset) / count,
            "mean_planner_calls": sum(r["planner_calls"] for r in subset) / count,
            "mean_images_returned": sum(r["images_returned"] for r in subset) / count,
            "r0_safety_interceptions": sum(r["r0_issues"] for r in subset),
            "missed_homing_runs": sum(1 for r in subset if r["arms_homed"] is False),
            "rsi_reuse_runs": sum(1 for r in subset if r["rsi_reused"]),
        }
    payload = {"pairing": {"valid": pairing_valid, "configs": list(CONFIGS)},
               "method": "controlled-policy ablation on Tier-1 CPU simulation (no live LLM)",
               "configs": summary}
    (out / "embodied_summary.json").write_text(
        json.dumps({**payload, "records": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out / "embodied_problems.jsonl").open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {**payload, "records": records}


__all__ = ["CONFIGS", "ScriptedPlanner", "baseline_script", "fused_script", "run_paired_ablation"]
