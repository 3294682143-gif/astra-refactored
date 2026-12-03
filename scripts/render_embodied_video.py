#!/usr/bin/env python
"""Offline embodied demo video renderer (Tier-1 keyframes / Tier-2 native PBR).

NOTE: this script is NEW in the MuJoCo integration plan (Stage 4) — the plan
referred to an existing scripts/render_embodied_video.py, but no such file
existed in the repository; this implements the planned interface from scratch.

    python scripts/render_embodied_video.py --backend cpu
    python scripts/render_embodied_video.py --backend mujoco
    python scripts/render_embodied_video.py --backend mujoco --split-compare

Tier-1 produces an honestly-labelled keyframe replay of the real 2D backend
artifacts; Tier-2 records the native MuJoCo rigid-physics render stream
(cam_demo_iso main + cam_head/cam_left_wrist insets + governance HUD, 30 fps).
The controlled stack_blocks policy is the same deterministic pick/place used
by the offline tests; no LLM is involved and no result is fabricated.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CANVAS = (1280, 720)

_PICK_PLACE_DEF = '''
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

POLICY_STEPS = [
    _PICK_PLACE_DEF,
    "pick_place('red block', (0.0, 0.05, 0.785))",
    "pick_place('yellow block', (0.0, 0.05, 0.825))",
    "pick_place('blue block', (0.0, 0.05, 0.865))",
    "robo.home('both')",
]


def _execute_policy(backend):
    from python.astra_embodied.backend import Ledger
    from python.astra_embodied.cell_sandbox import StatefulRobotCellSandbox
    from python.astra_embodied.robot_base import DualArmRobot

    robot = DualArmRobot(backend, ledger=Ledger())
    sandbox = StatefulRobotCellSandbox(robot)
    try:
        for code in POLICY_STEPS:
            # Default 30s watchdog: larger requests are refused by the cell gate
            # ("limits: 30s/65536B"), so do not raise the limit here.
            result = sandbox.execute_cell("render-video", code)
            if not result.ok:
                return {"policy_ok": False, "exception": result.exception}
    finally:
        sandbox.close_all()
    return {"policy_ok": True, "exception": None}


def _cpu_frame(backend, label: str):
    import io

    from PIL import Image, ImageDraw

    image = Image.open(io.BytesIO(backend.artifact("rgb_cam_head_high.png")))
    canvas = Image.new("RGB", CANVAS, (16, 18, 22))
    canvas.paste(image.resize((960, 540)), (0, 0))
    draw = ImageDraw.Draw(canvas)
    hud = [
        "Tier-1 CPU Kinematics (honest keyframe replay)",
        f"task={backend.task_family}  steps={backend.steps}  {label}",
        f"solved={backend._judge()['solved']}",
        "Native 3D PBR stream: use --backend mujoco",
    ]
    for line, text in enumerate(hud):
        draw.text((12, 552 + line * 20), text, fill=(225, 230, 235))
    draw.text((968, 20), "Tier-1 top-down", fill=(200, 205, 210))
    draw.text((968, 44), "geometric predicates", fill=(200, 205, 210))
    draw.text((968, 68), "no rigid dynamics", fill=(200, 205, 210))
    return canvas


def _write_video(frames, fps: int, out: Path) -> tuple[Path, str]:
    """MP4 via ffmpeg; an honestly-labelled GIF fallback when ffmpeg is absent."""
    if shutil.which("ffmpeg") is None:
        from PIL import Image

        target = out.with_suffix(".gif")
        target.parent.mkdir(parents=True, exist_ok=True)
        images = [frame if isinstance(frame, Image.Image) else Image.fromarray(frame)
                  for frame in frames]
        images[0].save(target, save_all=True, append_images=images[1:],
                       duration=max(20, int(1000 / fps)), loop=0)
        return target, "gif_fallback (ffmpeg not found on PATH)"
    import numpy as np

    out.parent.mkdir(parents=True, exist_ok=True)
    width, height = CANVAS
    command = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
               "-pix_fmt", "yuv420p", "-crf", "20", str(out)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert process.stdin is not None
    for frame in frames:
        array = frame if isinstance(frame, np.ndarray) else np.asarray(frame)
        process.stdin.write(array.tobytes())
    process.stdin.close()
    if process.wait() != 0:
        raise RuntimeError(f"ffmpeg failed to encode {out}")
    return out, "ffmpeg"


def run_cpu(task_family: str, seed: int):
    from python.astra_embodied.backend_factory import create_backend

    backend = create_backend(task_family, seed=seed, backend="cpu")
    frames = [_cpu_frame(backend, "initial")]
    outcome = _execute_policy(backend)
    for index in range(len(POLICY_STEPS)):
        frames.append(_cpu_frame(backend, f"policy step {index + 1}"))
    judge = backend.verify_physical()
    return backend, frames, {**outcome, "judge": judge}


def run_mujoco(task_family: str, seed: int):
    from python.astra_embodied.backend_factory import create_backend

    backend = create_backend(task_family, seed=seed, backend="mujoco", record_video=True)
    outcome = _execute_policy(backend)
    judge = backend.verify_physical()
    return backend, list(backend._frames), {**outcome, "judge": judge}


def _split_compare_png(cpu_frames, mj_frames, out: Path) -> Path:
    from PIL import Image, ImageDraw

    canvas = Image.new("RGB", (1280, 800), (16, 18, 22))
    draw = ImageDraw.Draw(canvas)
    draw.text((16, 8), "Tier-1 CPU Kinematics (keyframes)", fill=(225, 230, 235))
    draw.text((656, 8), "Tier-2 MuJoCo Rigid Physics (native 30fps)", fill=(225, 230, 235))
    for row, (cpu_index, mj_index) in enumerate(((0, 0), (-1, -1))):
        canvas.paste(cpu_frames[cpu_index].resize((640, 360)), (0, 32 + row * 384))
        canvas.paste(Image.fromarray(mj_frames[mj_index]).resize((640, 360)),
                     (640, 32 + row * 384))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, format="PNG")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Render the controlled stack_blocks demo to MP4")
    parser.add_argument("--task-family", default="stack_blocks")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--backend", choices=("cpu", "mujoco"), default="cpu")
    parser.add_argument("--fps", type=int, default=4, help="Tier-1 keyframe rate (Tier-2 is 30fps)")
    parser.add_argument("--out", default=None)
    parser.add_argument("--split-compare", action="store_true",
                        help="also emit a Tier-1 vs Tier-2 initial/final comparison PNG")
    args = parser.parse_args()
    if args.task_family != "stack_blocks":
        print(json.dumps({"error": "controlled policy currently covers stack_blocks only",
                          "task_family": args.task_family}, ensure_ascii=False))
        return 2
    out = Path(args.out) if args.out else (
        ROOT / "var" / "astra" / "embodied_video"
        / f"{args.task_family}_seed{args.seed}_{args.backend}.mp4")

    if args.backend == "cpu":
        backend, frames, outcome = run_cpu(args.task_family, args.seed)
        fps = args.fps
    else:
        backend, frames, outcome = run_mujoco(args.task_family, args.seed)
        fps = 30
    if not frames:
        print(json.dumps({"error": "no frames rendered", "outcome": outcome}, ensure_ascii=False))
        return 1
    written, encoder = _write_video(frames, fps, out)
    summary = {
        "backend": args.backend,
        "backend_tier": getattr(backend, "backend_tier", None),
        "task_family": args.task_family,
        "seed": args.seed,
        "frames": len(frames),
        "fps": fps,
        "solved": outcome["judge"]["solved"],
        "policy_ok": outcome["policy_ok"],
        "exception": outcome["exception"],
        "encoder": encoder,
        "out": str(written),
    }
    if args.split_compare:
        cpu_backend, cpu_frames, _ = run_cpu(args.task_family, args.seed)
        if args.backend == "mujoco":
            mj_frames = frames
        else:
            _, mj_frames, _ = run_mujoco(args.task_family, args.seed)
        compare = out.with_name(out.stem + "_compare.png")
        _split_compare_png(cpu_frames, mj_frames, compare)
        summary["split_compare"] = str(compare)
        cpu_backend.close()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    backend.close()
    return 0 if summary["solved"] else 1


if __name__ == "__main__":
    sys.exit(main())
