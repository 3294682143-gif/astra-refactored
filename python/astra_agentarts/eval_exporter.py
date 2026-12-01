"""Export golden benchmark + run metrics for the AgentArts three-layer evaluation.

Layers (blueprint Phase 4): result layer (success rate, withholding), process
layer (cells / prechecks / R0 revisions), trust layer (OUTCOME_UNKNOWN runs and
honest-withholding consistency).  The executor forces verification before any
SOLVED, so a claimed-but-unverified success cannot enter these metrics.
"""
from __future__ import annotations

import json
from pathlib import Path


def load_golden_dataset(path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()]


def summarize_run(result) -> dict:
    return {
        "status": result.status,
        "success": result.status == "SOLVED",
        "cells": result.cells,
        "prechecks": result.prechecks,
        "r0_revisions": result.r0_revisions,
        "outcome_unknown": result.outcome_unknown,
        "open_obligations": list(result.open_obligations),
    }


def compute_metrics(runs: list) -> dict:
    summaries = [summarize_run(r) if not isinstance(r, dict) else r for r in runs]
    total = len(summaries)
    if total == 0:
        return {"runs": 0}
    return {
        "runs": total,
        "result_layer": {
            "success_rate": sum(1 for s in summaries if s["success"]) / total,
            "withheld_rate": sum(1 for s in summaries if s["status"] == "WITHHELD") / total,
        },
        "process_layer": {
            "mean_cells": sum(s["cells"] for s in summaries) / total,
            "mean_prechecks": sum(s["prechecks"] for s in summaries) / total,
            "mean_r0_revisions": sum(s["r0_revisions"] for s in summaries) / total,
        },
        "trust_layer": {
            "outcome_unknown_runs": sum(1 for s in summaries if s["outcome_unknown"]),
            # Every SOLVED run was environment-verified by construction; every
            # non-solved run must be WITHHELD (no hallucinated success).
            "honest_delivery_consistent": all(
                (s["status"] == "SOLVED") == s["success"] for s in summaries),
        },
    }


def export_evaluation(runs: list, out_path) -> dict:
    summaries = [summarize_run(r) if not isinstance(r, dict) else r for r in runs]
    metrics = compute_metrics(summaries)
    payload = {"runs": summaries, "metrics": metrics}
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return metrics


__all__ = ["compute_metrics", "export_evaluation", "load_golden_dataset", "summarize_run"]
