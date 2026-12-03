#!/usr/bin/env python
"""Live MaaS-driven embodied solve experiment (real model + real governance loop).

Loads MODEL_* from my-first-agent/.env (or the process env), runs the embodied
executor with the real MaasPlanner against the Tier-1 CPU simulation, and
reports the honest outcome (SOLVED or WITHHELD).  The full event trajectory is
persisted for offline replay (R-6).

    python scripts/run_embodied_maas_live.py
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


def _log_event(row: dict) -> None:
    kind = row.get("kind", "EVENT")
    details = []
    for k in ("role", "verdict", "revision", "version", "arm", "reachable", "cell",
              "outcome", "exception", "solved", "open_obligations", "status", "reason", "admitted"):
        if k in row and row[k] is not None:
            details.append(f"{k}={row[k]}")
    print(f"[LIVE] {kind} " + " ".join(details), flush=True)


def main() -> int:
    _load_env()
    from python.astra_agentarts.embodied_executor import EmbodiedExecutor
    from python.astra_agentarts.maas_client import MaasPlanner

    planner = MaasPlanner.from_env()
    model_name = getattr(planner.client, "model", os.environ.get("MODEL_NAME", "unknown"))
    print(f"[INIT] starting live MaaS embodied solve (model={model_name}, task=stack_blocks, seed=0)", flush=True)
    # R0 stays strict; only the bounded-revision budget is widened (1 -> 2) so the
    # plan can actually converge under the panel's concrete feedback.
    executor = EmbodiedExecutor(planner=planner, max_cells=16, max_prechecks=20, max_r0_revisions=2,
                                distill_on_success=True, rsi_reuse=False, on_event=_log_event)
    result = executor.solve(
        "stack the red, yellow and blue blocks into a tower and home both arms",
        session_id="live-maas-1", task_family="stack_blocks", seed=0,
    )
    summary = {
        "status": result.status,
        "cells": result.cells,
        "prechecks": result.prechecks,
        "r0_revisions": result.r0_revisions,
        "outcome_unknown": result.outcome_unknown,
        "open_obligations": result.open_obligations,
        "planner_calls": planner.calls,
        "total_tokens": planner.total_tokens,
        "defects": result.defects,
        "event_count": len(result.events),
        "distill_admitted": result.distill.get("admitted") if result.distill else None,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("=== PLANNER CALL LOG ===")
    for index, entry in enumerate(planner.call_log):
        print(f"[{index}] role={entry['role']} finish={entry['finish_reason']} chars={entry['reply_chars']}")
        print("     head:", entry["reply_head"].replace("\n", " | ")[:300])
    out = ROOT / "var" / "astra" / "embodied_live"
    out.mkdir(parents=True, exist_ok=True)
    (out / "live_maas_stack.json").write_text(
        json.dumps({"summary": summary, "events": result.events,
                    "call_log": planner.call_log}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    executor.service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
