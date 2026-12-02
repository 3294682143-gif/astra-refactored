#!/usr/bin/env python
"""Live MaaS EXECUTION-layer validation (real model -> code cells -> sandbox ->
environment verdict), with the R0 pre-review panel disabled.

This isolates the PyRUA code-as-action execution chain: the live model writes
persistent Python cells against robo, the isolated sandbox executes them, and
the environment judge decides success.  R0 governance is validated separately
(fake-planner E2E + the strict live R0 experiments in 融合工作日志.md), so this
run is explicitly labelled as the execution-layer path (Ablation-NoR0 config),
NOT a full-governance run.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_env() -> None:
    env_path = ROOT.parent / "my-first-agent" / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())


def main() -> int:
    _load_env()
    from python.astra_agentarts.embodied_executor import EmbodiedExecutor
    from python.astra_agentarts.maas_client import MaasPlanner

    planner = MaasPlanner.from_env()
    executor = EmbodiedExecutor(planner=planner, max_cells=20, max_r0_revisions=0,
                                r0_enabled=False, distill_on_success=True, rsi_reuse=False)
    result = executor.solve(
        "stack the red, yellow and blue blocks into a tower and home both arms",
        session_id="live-maas-exec", task_family="stack_blocks", seed=0,
    )
    summary = {
        "path": "execution-layer (R0 disabled, declared)",
        "status": result.status,
        "cells": result.cells,
        "prechecks": result.prechecks,
        "outcome_unknown": result.outcome_unknown,
        "open_obligations": result.open_obligations,
        "planner_calls": planner.calls,
        "defects": result.defects,
        "distill_admitted": result.distill.get("admitted") if result.distill else None,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("=== PLANNER CALL LOG ===")
    for index, entry in enumerate(planner.call_log):
        print(f"[{index}] role={entry['role']} finish={entry['finish_reason']} chars={entry['reply_chars']}")
        print("     head:", entry["reply_head"].replace("\n", " | ")[:240])
    out = ROOT / "var" / "astra" / "embodied_live"
    out.mkdir(parents=True, exist_ok=True)
    (out / "live_maas_executor.json").write_text(
        json.dumps({"summary": summary, "events": result.events,
                    "call_log": planner.call_log}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    executor.service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
