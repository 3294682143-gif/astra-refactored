#!/usr/bin/env python
"""Unified dual-kernel live runner (Python Host v1.5 <-> Node AgentHostFlow).

Drives a REAL MaaS model through the official dual-kernel entry point
``user_agent.ReasoningAgent(engine="ts", domain="embodied", backend=...)`` and
records the honest outcome plus every artifact needed for deterministic video
replay (session events, model-authored cell history, token/call ledger).

    python scripts/run_dual_kernel_live.py --backend mujoco --task-family solve_equation --seed 0 \
        --model openpangu-2.1-pro --verify-rsi-reuse --export-video

MaaS credentials are read from the process environment only (MODEL_URL /
MODEL_NAME / MODEL_API_KEY); the --model flag overrides MODEL_NAME for the
strong-vs-lightweight comparison without persisting anything.
"""
from __future__ import annotations

import argparse
import json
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

WATCH_KINDS = {"CONTRACT", "R0_REVIEW", "KINEMATIC_CHECK", "PYTHON_CELL", "VERIFY_SCENE",
               "RSI_DISTILL", "FINAL", "ACTION_PARSE_FAILED", "RSI_REUSE", "M1_PLAN",
               "MATH_ASSET"}


def _libero_instruction(task_family: str) -> str:
    suite, _, task_part = task_family.partition(":task")
    from python.astra_embodied.sim_backend_libero import list_libero_tasks

    index = int(task_part) if task_part else 1
    for row in list_libero_tasks(suite):
        if row["task"] == index:
            return row["language"] + " Then home both arms."
    return f"complete {task_family} and home both arms"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dual-kernel MaaS live runner (Host v1.5 <-> Node)")
    parser.add_argument("--backend", choices=("cpu", "mujoco", "libero"), required=True)
    parser.add_argument("--task-family", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--model", default=None, help="MaaS model id override (strong vs light)")
    parser.add_argument("--max-cells", type=int, default=16)
    parser.add_argument("--max-prechecks", type=int, default=20)
    parser.add_argument("--max-r0", type=int, default=2)
    parser.add_argument("--verify-rsi-reuse", action="store_true")
    parser.add_argument("--export-video", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "var" / "astra" / "embodied_live"))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.model:
        import os

        os.environ["MODEL_NAME"] = args.model
    import user_agent
    from mathagent.user_client import create_maas_client_from_env

    problem = (TASK_PROMPTS.get(args.task_family) if args.backend != "libero"
               else None) or _libero_instruction(args.task_family)
    events: list[dict] = []

    def observer(event):
        if isinstance(event, dict):
            kind = event.get("kind") or event.get("event") or event.get("type")
            if kind in WATCH_KINDS:
                brief = {k: v for k, v in event.items()
                         if k in ("verdict", "revision", "cell", "solved", "status", "reason")}
                print(f"[DUAL] {kind} {brief}", flush=True)
            events.append(event)

    client = create_maas_client_from_env()
    model_name = args.model or __import__("os").environ.get("MODEL_NAME", "unknown")
    print(f"[INIT] backend={args.backend} task={args.task_family} seed={args.seed} model={model_name}",
          flush=True)
    agent = user_agent.ReasoningAgent(
        client=client, engine="ts", domain="embodied", backend=args.backend,
        task_family=args.task_family, seed=args.seed,
        max_cells=args.max_cells, max_prechecks=args.max_prechecks, max_r0=args.max_r0,
        problem_seconds=600, observer=observer,
    )
    started = time.perf_counter()
    result = agent.solve(problem)
    elapsed_s = round(time.perf_counter() - started, 3)

    embodied = result.get("embodiedResult") or {}
    # The TS loop returns full, untruncated code in embodiedResult.cellHistory;
    # the events stream only carries a bounded diagnostic projection.
    cell_history = list(embodied.get("cellHistory") or [])
    session_log = (result.get("sessionLog") or result.get("session_log")
                   or result.get("events") or [])
    if not cell_history:
        for row in session_log:
            if isinstance(row, dict) and row.get("kind") == "PYTHON_CELL":
                data = row.get("data") or row.get("payload") or {}
                if data.get("code"):
                    cell_history.append(data["code"])
    metrics = {
        "status": result.get("runStatus") or result.get("status"),
        "strictAcceptance": result.get("strictAcceptance"),
        "openObligations": embodied.get("openObligations") or result.get("openObligations"),
        "cells": embodied.get("cells", result.get("cells")),
        "prechecks": embodied.get("prechecks", result.get("prechecks")),
        "r0Revisions": embodied.get("r0Revisions", result.get("r0Revisions")),
        "outcomeUnknown": embodied.get("outcomeUnknown", result.get("outcomeUnknown")),
        "backendTier": embodied.get("backendTier") or result.get("backendTier"),
        "backend": args.backend,
        "task_family": args.task_family,
        "seed": args.seed,
        "model": model_name,
        "elapsed_s": elapsed_s,
        "logical_model_calls": result.get("modelCalls") or result.get("logicalModelCalls"),
        "total_tokens": (result.get("tokenUsage") or result.get("usage") or {}).get("total_tokens")
        if isinstance(result.get("tokenUsage") or result.get("usage"), dict) else None,
        "cell_count": len(cell_history),
    }
    tag = f"{args.backend}_{args.task_family.replace(':', '_')}_s{args.seed}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    record = {
        "metrics": metrics, "cell_history": cell_history, "events": result.get("events"),
        "result_keys": sorted(result.keys()),
        "sessionLog": session_log,
    }
    record_path = out / f"dual_{tag}.json"
    record_path.write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
    print("METRICS:", json.dumps(metrics, ensure_ascii=False), flush=True)
    print("RECORD:", record_path, flush=True)

    reuse_summary = None
    if args.verify_rsi_reuse and metrics["status"] == "SOLVED":
        reuse_agent = user_agent.ReasoningAgent(
            client=client, engine="ts", domain="embodied", backend=args.backend,
            task_family=args.task_family, seed=42, max_r0=args.max_r0, problem_seconds=300,
        )
        reuse_started = time.perf_counter()
        reuse = reuse_agent.solve(problem)
        reuse_summary = {"status": reuse.get("runStatus") or reuse.get("status"),
                         "seed": 42, "elapsed_s": round(time.perf_counter() - reuse_started, 3)}
        print("RSI_REUSE:", json.dumps(reuse_summary), flush=True)
        metrics["rsi_reuse"] = reuse_summary

    if args.export_video:
        from scripts.compose_demo_video import compose_from_record

        videos = compose_from_record(record_path, out)
        print("VIDEOS:", json.dumps(videos, ensure_ascii=False), flush=True)
    return 0 if metrics["status"] == "SOLVED" else 1


if __name__ == "__main__":
    sys.exit(main())
