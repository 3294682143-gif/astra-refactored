#!/usr/bin/env python
"""Build three real offline replay archives (L2/L3) from controlled-policy runs.

The three representative tasks are executed by the real executor against the
Tier-1 simulation; every event, budget and verdict is the actual run record
(never hand-written), satisfying R-6 offline replay.  Each event additionally
carries a SHA-256 `__chain` link (same chained-hash semantics as the TS
SessionLog), so the archive is tamper-evident and replayable offline.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from python.astra_agentarts.embodied_executor import EmbodiedExecutor  # noqa: E402
from python.astra_agentarts.evaluation_compare import ScriptedPlanner, fused_script  # noqa: E402
from python.astra_embodied.sim_backend_cpu import CpuTabletopDualArmBackend  # noqa: E402

OUT_DIR = ROOT / "python" / "astra_web" / "replay_data"


def _canonical(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _chain_events(events: list[dict]) -> list[dict]:
    chained = []
    previous = ""
    for index, event in enumerate(events):
        kind = event["kind"]
        data = {key: value for key, value in event.items() if key != "kind"}
        digest = hashlib.sha256((previous + "|" + kind + "|" + _canonical(data)).encode("utf-8")).hexdigest()
        chained.append({"seq": index + 1, "kind": kind, "data": data, "__chain": digest})
        previous = digest
    return chained


def build_archive(task: dict) -> dict:
    planner = ScriptedPlanner(fused_script(task["targets"]))
    executor = EmbodiedExecutor(planner=planner, distill_on_success=True, rsi_reuse=False)
    result = executor.solve(task["instruction"], session_id=task["task_id"],
                            task_family=task["task_family"], seed=task["seed"])
    events = _chain_events(result.events)
    archive = {
        "schema": "zygos-embodied-replay-v1",
        "task": {"task_id": task["task_id"], "task_family": task["task_family"],
                 "seed": task["seed"], "instruction": task["instruction"]},
        "result": {
            "status": result.status, "open_obligations": result.open_obligations,
            "cells": result.cells, "prechecks": result.prechecks,
            "r0_revisions": result.r0_revisions, "outcome_unknown": result.outcome_unknown,
            "rsi_reused": result.rsi_reused,
            "distill_admitted": result.distill.get("admitted") if result.distill else None,
        },
        "events": events,
        "chain_head": events[-1]["__chain"] if events else "",
        "generated_by": "controlled-policy executor on Tier-1 CPU simulation (no live LLM)",
    }
    executor.service.close()
    return archive


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # solve_equation 的答案由确定性初始化器给出（seed 决定）。
    eq_backend = CpuTabletopDualArmBackend("solve_equation", seed=0)
    answer = eq_backend.equation["answer"]
    eq_instruction = eq_backend.instruction
    tasks = [
        {"task_id": "stack_s0", "task_family": "stack_blocks", "seed": 0,
         "instruction": "stack the red, yellow and blue blocks into a tower and home both arms",
         "targets": (("red block", (0.0, 0.05, 0.785)), ("yellow block", (0.0, 0.05, 0.825)),
                     ("blue block", (0.0, 0.05, 0.865)))},
        {"task_id": "align_s3", "task_family": "align_blocks", "seed": 3,
         "instruction": "align the three blocks along the line without touching the cluster, then home both arms",
         "targets": (("block 1", (-0.06, 0.0, 0.805)), ("block 2", (0.0, 0.0, 0.805)),
                     ("block 3", (0.06, 0.0, 0.805)))},
        {"task_id": "solve_eq_s0", "task_family": "solve_equation", "seed": 0,
         "instruction": eq_instruction,
         "targets": ((str(answer), (0.05, 0.0, 0.805)),)},
    ]
    summaries = []
    for task in tasks:
        archive = build_archive(task)
        out = OUT_DIR / f"{task['task_id']}.json"
        out.write_text(json.dumps(archive, ensure_ascii=False, indent=2), encoding="utf-8")
        summaries.append({"task_id": task["task_id"], "status": archive["result"]["status"],
                          "events": len(archive["events"]), "chain_head": archive["chain_head"][:16]})
        print(f"{task['task_id']}: {archive['result']['status']} events={len(archive['events'])} chain={archive['chain_head'][:16]}…")
    (OUT_DIR / "index.json").write_text(json.dumps({"archives": summaries}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(s["status"] == "SOLVED" for s in summaries) else 1


if __name__ == "__main__":
    sys.exit(main())
