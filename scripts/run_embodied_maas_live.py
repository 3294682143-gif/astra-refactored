#!/usr/bin/env python
"""Live MaaS-driven embodied solve experiment (real model + real governance loop).

Loads MODEL_* from my-first-agent/.env (or the process env), runs the embodied
executor with the real MaasPlanner against the selected backend (Tier-1 CPU by
default, Tier-2 MuJoCo when installed), and reports the honest outcome (SOLVED
or WITHHELD).  The full event trajectory is persisted for offline replay (R-6).

    python scripts/run_embodied_maas_live.py --backend cpu --task-family stack_blocks --seed 0
    python scripts/run_embodied_maas_live.py --backend cpu --verify-rsi-reuse
    python scripts/run_embodied_maas_live.py --backend mujoco --verify-rsi-reuse --record-video

``--verify-rsi-reuse``: after a SOLVED run whose distillation was admitted,
re-run on the unseen seed 42 with rsi_reuse=True and report the zero-LLM reuse
metrics (planner calls delta, elapsed seconds, status).
``--record-video``: Tier-2 backends export the recorded native render stream
via ``backend.export_video``; Tier-1 keeps using scripts/render_embodied_video.py.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TASK_PROMPTS = {
    "stack_blocks": "stack the red, yellow and blue blocks into a tower and home both arms",
    "align_blocks": "align block 1, block 2 and block 3 in a straight row and home both arms",
    "solve_equation": "solve the shown equation, place the correct digit block into the answer slot and home both arms",
    "insert_peg_slot": "insert the peg into the slot and home both arms",
    "organize_table": "organize the tabletop objects into their target places and home both arms",
    "count_and_sort": "count and sort the digit blocks as instructed and home both arms",
}


def _load_env() -> None:
    env_path = ROOT.parent / "my-first-agent" / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Live MaaS embodied SOLVED + RSI distillation experiment")
    parser.add_argument("--task-family", default="stack_blocks")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--backend", choices=("cpu", "mujoco", "auto"), default="cpu")
    parser.add_argument("--max-cells", type=int, default=16)
    parser.add_argument("--max-prechecks", type=int, default=20)
    parser.add_argument("--max-r0-revisions", type=int, default=2)
    parser.add_argument("--skill-name", default=None,
                        help="distilled skill name (default {task_family}_maas_live_rsi; "
                             "never overwrites the repository baseline skill)")
    parser.add_argument("--verify-rsi-reuse", action="store_true",
                        help="after SOLVED + admitted distillation, verify zero-LLM reuse on unseen seed 42")
    parser.add_argument("--record-video", action="store_true",
                        help="export the backend's recorded render stream to MP4 after the run")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    _load_env()
    from python.astra_agentarts.embodied_executor import EmbodiedExecutor
    from python.astra_agentarts.maas_client import MaasPlanner
    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

    skill_name = args.skill_name or f"{args.task_family}_maas_live_rsi"
    task = TASK_PROMPTS.get(args.task_family,
                            f"complete the {args.task_family} task and home both arms")
    planner = MaasPlanner.from_env()
    service = ZygosEmbodiedMcpService(backend_kind=args.backend, record_video=args.record_video)
    # R0 stays strict; only the bounded-revision budget is widened (1 -> 2) so the
    # plan can actually converge under the panel's concrete feedback.
    executor = EmbodiedExecutor(planner=planner, service=service,
                                max_cells=args.max_cells, max_prechecks=args.max_prechecks,
                                max_r0_revisions=args.max_r0_revisions,
                                distill_on_success=True, rsi_reuse=False,
                                distill_skill_name=skill_name, distill_provenance="live_maas_llm")
    result = executor.solve(task, session_id="live-maas-1",
                            task_family=args.task_family, seed=args.seed)
    summary = {
        "status": result.status,
        "task_family": args.task_family,
        "seed": args.seed,
        "backend": args.backend,
        "backend_tier": result.backend_tier,
        "skill_name": skill_name,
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

    if args.verify_rsi_reuse and result.status == "SOLVED" and result.distill \
            and result.distill.get("admitted"):
        reuse_service = ZygosEmbodiedMcpService(backend_kind=args.backend)
        reuse_executor = EmbodiedExecutor(service=reuse_service, planner=planner, rsi_reuse=True)
        calls_before = planner.calls
        started = time.perf_counter()
        reuse = reuse_executor.solve(task, session_id="live-maas-rsi-reuse",
                                     task_family=args.task_family, seed=42)
        summary["rsi_reuse_check"] = {
            "seed": 42,
            "status": reuse.status,
            "rsi_reused": reuse.rsi_reused,
            "planner_calls": planner.calls - calls_before,
            "elapsed_s": round(time.perf_counter() - started, 3),
            "backend_tier": reuse.backend_tier,
        }
        reuse_service.close()

    if args.record_video:
        session = service.sessions.get("live-maas-1")
        export = getattr(getattr(session, "backend", None), "export_video", None)
        if callable(export):
            target = ROOT / "var" / "astra" / "embodied_live" / f"{skill_name}.mp4"
            target.parent.mkdir(parents=True, exist_ok=True)
            summary["video"] = str(export(target))
        else:
            summary["video"] = "unavailable on Tier-1 (use scripts/render_embodied_video.py for offline replay)"

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("=== PLANNER CALL LOG ===")
    for index, entry in enumerate(planner.call_log):
        print(f"[{index}] role={entry['role']} finish={entry['finish_reason']} chars={entry['reply_chars']}")
        print("     head:", entry["reply_head"].replace("\n", " | ")[:300])
    out = ROOT / "var" / "astra" / "embodied_live"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"live_maas_{args.task_family}_seed{args.seed}.json").write_text(
        json.dumps({"summary": summary, "events": result.events}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
