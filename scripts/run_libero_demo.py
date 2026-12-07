#!/usr/bin/env python
"""Reproducible LIBERO basket-placement demo driven by the astra embodied stack.

Run INSIDE the RPent virtual environment (its simulator stack lives there):

    cd RPent && source .venv/bin/activate
    export LIBERO_TYPE=pro ROBOT_PLATFORM=LIBERO MUJOCO_GL=osmesa \
           PYOPENGL_PLATFORM=osmesa LIBERO_CONFIG_PATH=<writable-dir> \
           RPENT_ROOT=<RPent checkout>
    python ../astra-refactored/scripts/run_libero_demo.py --task 1 --seed 0

The controlled policy is TRUSTED demonstration code authored by this project
(NOT model-generated), so it drives the astra DualArmRobot primitives directly
instead of going through the 30 s model-cell sandbox watchdog.  The governing
evidence chain is unchanged: dynamic ground-truth locate, measured grasp
feedback, and the environment's own success predicate via verify_physical().
The episode is exported as a 1024x1024 MP4 through RPent's native recorder.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="astra x LIBERO successful basket demo (HD)")
    parser.add_argument("--task", type=int, default=1, help="LIBERO object_swap task index (1 = cream cheese)")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", default=str(ROOT / "var" / "astra" / "embodied_live"),
                        help="directory for the exported MP4 and summary")
    args = parser.parse_args()

    from python.astra_embodied.backend import Ledger
    from python.astra_embodied.backend_factory import create_backend
    from python.astra_embodied.robot_base import DualArmRobot

    task_family = f"libero_object_swap:task{args.task}"
    backend = create_backend(task_family, seed=args.seed, backend="libero", record_video=True)
    robot = DualArmRobot(backend, ledger=Ledger())
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        # Verified trajectory: grasp at the body centre of mass (tall LIBERO
        # bottles slip when held at the cap), carry high above the basket rim,
        # release over the cavity, then home.
        loc = robot.locate("cream cheese")
        assert loc.found, "target object not found"
        c = list(loc.center_xyz)
        print("move above:", robot.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct"), flush=True)
        print("move grasp:", robot.move_to(c, arm="left", pitch=45, path="direct"), flush=True)
        grasp = robot.set_gripper("left", "close")
        print("grasp:", grasp, flush=True)
        assert grasp.holding, "grasp failed"
        print("lift:", robot.move_to([c[0], c[1], c[2] + 0.12], arm="left", pitch=45, path="direct"), flush=True)
        basket = robot.locate("basket")
        assert basket.found, "basket not found"
        bx, by, bz = list(basket.center_xyz)
        print("carry:", robot.move_to([bx, by, bz + 0.16], arm="left", pitch=45,
                                      path="direct", gripper=1.0), flush=True)
        print("release:", robot.set_gripper("left", "open"), flush=True)
        print("home:", robot.home("both"), flush=True)
        print("HOME DIAG target:", backend._home_eef, "actual eef:", backend._eef(), flush=True)

        judge = backend.verify_physical()
        video = str(backend.export_video(out / "libero_basket_demo_hd.mp4"))
        summary = {
            "task_family": task_family,
            "seed": args.seed,
            "environment_solved": judge.get("solved"),
            "arms_homed": judge.get("arms_homed"),
            "grippers_open": judge.get("grippers_open"),
            "placements": judge.get("placements"),
            "backendTier": backend.backend_tier,
            "env_steps": backend.env_steps(),
            "video": video,
            "video_resolution": "1024x1024",
        }
        (out / "libero_demo_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if judge.get("solved") else 1
    finally:
        backend.close()


if __name__ == "__main__":
    sys.exit(main())
