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

WATCH_KINDS = {"CONTRACT", "R0_REVIEW", "KINEMATIC_CHECK", "PYTHON_CELL", "VERIFY_SCENE",
               "RSI_DISTILL", "FINAL", "ACTION_PARSE_FAILED", "RSI_REUSE", "M1_PLAN",
               "MATH_ASSET", "model_returned", "effect_returned"}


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
    parser.add_argument("--max-model-calls", type=int, default=64)
    parser.add_argument("--problem-seconds", type=float, default=1200.0)
    parser.add_argument("--verify-rsi-reuse", action="store_true")
    parser.add_argument("--export-video", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "var" / "astra" / "embodied_live"))
    return parser.parse_args()


def _client_accounting(client) -> tuple[int | None, int | None]:
    """Read the client's real journal without estimating or double-counting."""
    snapshot = getattr(client, "snapshot", None)
    if not callable(snapshot):
        return None, None
    try:
        records = snapshot()
    except Exception:
        return None, None
    if not isinstance(records, list):
        return None, None
    settled = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        key = (row.get("sessionId"), row.get("requestId"))
        if all(isinstance(part, str) and part for part in key):
            settled[key] = row
    total_tokens = 0
    remote_rows = False
    for row in settled.values():
        if row.get("state") not in ("REMOTE_TERMINAL_CONFIRMED", "OUTCOME_UNKNOWN"):
            continue
        remote_rows = True
        usage = row.get("usage")
        if not isinstance(usage, dict) or type(usage.get("total_tokens")) is not int:
            return len(settled), None
        total_tokens += usage["total_tokens"]
    return len(settled), total_tokens if remote_rows or not settled else None


def _run_accounting(result: dict, client) -> tuple[int | None, int | None]:
    """Prefer exact run metrics, then real top-level usage and client journal."""
    run_metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    logical = run_metrics.get("logical_model_calls")
    total_tokens = run_metrics.get("total_tokens")
    exact_tokens = run_metrics.get("exact_tokens")
    if (total_tokens is None and type(exact_tokens) is int
            and run_metrics.get("is_token_estimated") is not True
            and not run_metrics.get("unknown_usage_requests", 0)):
        total_tokens = exact_tokens
    if logical is None:
        logical = result.get("logicalModelCalls")
    if logical is None:
        logical = result.get("modelCalls")
    usage = result.get("tokenUsage")
    if not isinstance(usage, dict):
        usage = result.get("usage")
    if (total_tokens is None and isinstance(usage, dict)
            and type(usage.get("total_tokens")) is int):
        total_tokens = usage["total_tokens"]
    if logical is None or total_tokens is None:
        client_logical, client_tokens = _client_accounting(client)
        if logical is None:
            logical = client_logical
        if total_tokens is None:
            total_tokens = client_tokens
    return logical, total_tokens


def _result_events(result: dict, observed_events: list[dict]) -> list[dict]:
    """Keep Host-observed events when a failed run has no final event array."""
    rows = result.get("events")
    return rows if isinstance(rows, list) else observed_events


def _rsi_reused(result: dict) -> bool:
    rows = (result.get("events") or result.get("sessionLog")
            or result.get("session_log") or [])
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") != "RSI_REUSE":
            continue
        data = row.get("data") or row.get("payload") or {}
        if isinstance(data, dict) and data.get("solved") is True:
            return True
    return False


def main() -> int:
    args = parse_args()
    if args.model:
        os.environ["MODEL_NAME"] = args.model
    if args.backend == "libero":
        os.environ["ASTRA_LIBERO_RUNS_ROOT"] = str(Path(args.out).resolve() / "live_runs")
    import user_agent
    from mathagent.huawei_maas_client import create_maas_client_from_env
    from python.astra_bridge.public_chat_port import PublicChatPort

    problem = (TASK_PROMPTS.get(args.task_family) if args.backend != "libero"
               else None) or _libero_instruction(args.task_family)
    events: list[dict] = []

    def observer(event):
        if isinstance(event, dict):
            kind = event.get("kind") or event.get("event") or event.get("type")
            if kind in WATCH_KINDS:
                payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                merged = {**event, **payload}
                brief = {k: merged[k] for k in (
                    "requestId", "phase", "transportStatus", "dispatchState",
                    "action", "verdict", "revision", "cell", "cellIndex", "solved",
                    "status", "reason",
                ) if k in merged}
                print(f"[DUAL] {kind} {brief}", flush=True)
            events.append(event)

    connector = create_maas_client_from_env()
    client = PublicChatPort(connector, request_seconds=args.problem_seconds)
    model_name = args.model or __import__("os").environ.get("MODEL_NAME", "unknown")
    print(f"[INIT] backend={args.backend} task={args.task_family} seed={args.seed} model={model_name}",
          flush=True)
    agent = user_agent.ReasoningAgent(
        client=client, engine="ts", domain="embodied", backend=args.backend,
        task_family=args.task_family, seed=args.seed,
        max_cells=args.max_cells, max_prechecks=args.max_prechecks, max_r0=args.max_r0,
        max_model_calls=args.max_model_calls, problem_seconds=args.problem_seconds, observer=observer,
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
    logical_model_calls, total_tokens = _run_accounting(result, client)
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
        "logical_model_calls": logical_model_calls,
        "total_tokens": total_tokens,
        "cell_count": len(cell_history),
    }
    tag = f"{args.backend}_{args.task_family.replace(':', '_')}_s{args.seed}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    record = {
        "metrics": metrics, "cell_history": cell_history,
        "events": _result_events(result, events),
        "result_keys": sorted(result.keys()),
        "error": {
            "code": result.get("code"),
            "stage": result.get("stage"),
            "reason": result.get("reason"),
            "stopReason": result.get("stopReason"),
            "childCode": result.get("childCode"),
        },
        "sessionLog": session_log,
    }
    record_path = out / f"dual_{tag}.json"
    record_path.write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
    print("METRICS:", json.dumps(metrics, ensure_ascii=False), flush=True)
    print("RECORD:", record_path, flush=True)

    reuse_summary = None
    if args.verify_rsi_reuse and metrics["status"] == "SOLVED":
        reuse_connector = create_maas_client_from_env()
        reuse_client = PublicChatPort(reuse_connector, request_seconds=300.0)
        reuse_agent = user_agent.ReasoningAgent(
            client=reuse_client, engine="ts", domain="embodied", backend=args.backend,
            task_family=args.task_family, seed=42, max_r0=args.max_r0, problem_seconds=300,
        )
        reuse_started = time.perf_counter()
        reuse = reuse_agent.solve(problem)
        reuse_logical, reuse_tokens = _run_accounting(reuse, reuse_client)
        reuse_summary = {
            "status": reuse.get("runStatus") or reuse.get("status"),
            "seed": 42,
            "elapsed_s": round(time.perf_counter() - reuse_started, 3),
            "logical_model_calls": reuse_logical,
            "total_tokens": reuse_tokens,
            "rsi_reused": _rsi_reused(reuse),
        }
        print("RSI_REUSE:", json.dumps(reuse_summary), flush=True)
        metrics["rsi_reuse"] = reuse_summary

        record_path.write_text(json.dumps(record, ensure_ascii=False, default=str, indent=2))
    if args.export_video:
        if metrics["status"] != "SOLVED":
            print("VIDEOS: SKIPPED (run is not SOLVED)", flush=True)
        else:
            if args.backend == "libero":
                os.environ["ASTRA_LIBERO_RUNS_ROOT"] = str(out.resolve() / "replay_runs")
            from scripts.compose_demo_video import compose_from_record

            videos = compose_from_record(record_path, out)
            print("VIDEOS:", json.dumps(videos, ensure_ascii=False), flush=True)
    if metrics["status"] != "SOLVED":
        return 1
    if reuse_summary is not None and (
        reuse_summary["status"] != "SOLVED"
        or reuse_summary["rsi_reused"] is not True
        or reuse_summary["logical_model_calls"] != 0
    ):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
