#!/usr/bin/env python
"""Generate the official paired-ablation artifacts (Gate-4).

Runs the six configurations over representative task instances (same seeds,
strictly paired) and writes python/astra_web/ablation_data/{embodied_summary.json,
embodied_problems.jsonl}.  Controlled-policy ablation on the Tier-1 CPU
simulation; no live LLM and no GPU required.

    python scripts/run_embodied_ablation.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from python.astra_agentarts.evaluation_compare import run_paired_ablation  # noqa: E402

TASKS = [
    {"task_id": "stack-s0", "task_family": "stack_blocks", "seed": 0,
     "instruction": "stack the red, yellow and blue blocks into a tower and home both arms",
     "targets": (("red block", (0.0, 0.05, 0.785)), ("yellow block", (0.0, 0.05, 0.825)),
                 ("blue block", (0.0, 0.05, 0.865)))},
    {"task_id": "stack-s1", "task_family": "stack_blocks", "seed": 1,
     "instruction": "stack the red, yellow and blue blocks into a tower and home both arms",
     "targets": (("red block", (0.0, 0.05, 0.785)), ("yellow block", (0.0, 0.05, 0.825)),
                 ("blue block", (0.0, 0.05, 0.865)))},
    {"task_id": "align-s3", "task_family": "align_blocks", "seed": 3,
     "instruction": "align the three blocks along the line without touching the cluster, then home both arms",
     "targets": (("block 1", (-0.06, 0.0, 0.805)), ("block 2", (0.0, 0.0, 0.805)),
                 ("block 3", (0.06, 0.0, 0.805)))},
]


def main() -> int:
    out_dir = ROOT / "python" / "astra_web" / "ablation_data"
    outcome = run_paired_ablation(TASKS, out_dir=out_dir)
    print(json.dumps({"pairing": outcome["pairing"], "configs": outcome["configs"]},
                     ensure_ascii=False, indent=2))
    return 0 if outcome["pairing"]["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
