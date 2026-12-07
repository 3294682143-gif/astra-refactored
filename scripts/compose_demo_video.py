#!/usr/bin/env python
"""Deterministic demo-video composer for dual-kernel live records.

Replays the model's OWN cell history (never edited) on the matching real-physics
backend with recording enabled, then exports TWO ~15 s MP4 deliverables plus
keyframes:

- ``<tag>_raw_1024.mp4``: clean 1024x1024 native simulation with a small corner
  watermark (backend / task / seed / model), no cosmetic edits.
- ``<tag>_hud_demo.mp4``: split governance view (physics viewport on the left,
  live dual-kernel HUD on the right: R0 reviews, current cell, holding/placement
  evidence, token ledger and the final SOLVED stamp).

The 30 s model-cell watchdog is untouched: replay happens cell-by-cell through
the same sandbox, and video timing is only frame selection/resampling.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _font(size: int):
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        return ImageFont.load_default()


def _to_image(frame) -> Image.Image:
    if isinstance(frame, Image.Image):
        return frame.convert("RGB")
    return Image.fromarray(np.asarray(frame, dtype=np.uint8)).convert("RGB")


def _fit(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    copy = image.copy()
    copy.thumbnail(size, Image.LANCZOS)
    canvas = Image.new("RGB", size, (14, 16, 20))
    canvas.paste(copy, ((size[0] - copy.width) // 2, (size[1] - copy.height) // 2))
    return canvas


def _duration_resample(frames: list, target_s: float = 15.0) -> list:
    """Uniformly resample the REAL frame sequence into a 14-16 s clip."""
    if not frames:
        return frames
    target = int(round(target_s * 20))
    indices = np.linspace(0, len(frames) - 1, target).round().astype(int)
    return [frames[int(i)] for i in indices]


def _write_mp4(frames: list, target: Path, fps: int = 20) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True)
    if not frames:
        raise RuntimeError("no frames to write")
    import imageio.v2 as imageio

    writer = imageio.get_writer(str(target), fps=fps, codec="libx264",
                                pixelformat="yuv420p", macro_block_size=None)
    try:
        for frame in frames:
            writer.append_data(np.asarray(_to_image(frame)))
    finally:
        writer.close()
    return {"path": str(target), "frames": len(frames), "fps": fps,
            "duration_s": round(len(frames) / fps, 3)}


def _watermark(image: Image.Image, text: str) -> Image.Image:
    out = image.copy()
    draw = ImageDraw.Draw(out)
    draw.rectangle((8, 8, 8 + 7 * len(text) + 12, 34), fill=(12, 14, 18))
    draw.text((14, 12), text, fill=(180, 220, 255), font=_font(15))
    return out


def _hud_frame(frame, meta: dict, event_line: str, stamp: str) -> Image.Image:
    """Split view: native physics on the left, governance HUD on the right."""
    canvas = Image.new("RGB", (1600, 900), (12, 14, 18))
    canvas.paste(_fit(_to_image(frame), (860, 860)), (10, 20))
    draw = ImageDraw.Draw(canvas)
    x = 900
    draw.text((x, 30), "Zygos-Embodied · Dual-kernel Live", fill=(230, 240, 255), font=_font(26))
    lines = [
        f"Backend: {meta.get('backendTier') or meta.get('backend')}",
        f"Task:    {meta.get('task_family')}",
        f"Seed:    {meta.get('seed')}",
        f"Model:   {meta.get('model')}",
        "",
        "Python Host v1.5  <->  Node AgentHostFlow",
        "R0 3-reviewer fail-closed gate",
        event_line,
        "",
        f"Cells: {meta.get('cells')}   R0 rev: {meta.get('r0Revisions')}",
        f"Tokens: {meta.get('total_tokens')}   Calls: {meta.get('logical_model_calls')}",
    ]
    for i, line in enumerate(lines):
        draw.text((x, 90 + 34 * i), line, fill=(190, 205, 225), font=_font(20))
    if stamp:
        color = (60, 200, 120) if stamp == "SOLVED" else (230, 170, 60)
        draw.rectangle((x - 10, 700, x + 360, 790), outline=color, width=4)
        draw.text((x + 20, 720), stamp, fill=color, font=_font(44))
    return canvas


_REPLAY_STATEFUL_CALLS = {"move_to", "move_pose", "set_gripper", "home", "release"}


def _has_replay_stateful_call(statement: ast.stmt) -> bool:
    return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr in _REPLAY_STATEFUL_CALLS
               for node in ast.walk(statement))


def _split_replay_cell(cell: str) -> list[str]:
    """Split only at repeated stateful statements, preserving statement order."""
    try:
        tree = ast.parse(cell)
    except SyntaxError:
        return [cell]
    segments = []
    current = []
    split = False
    for statement in tree.body:
        if current and _has_replay_stateful_call(statement) and any(
                _has_replay_stateful_call(item) for item in current):
            segments.append(ast.unparse(ast.Module(body=current, type_ignores=[])))
            current = []
            split = True
        current.append(statement)
    if not split:
        return [cell]
    if current:
        segments.append(ast.unparse(ast.Module(body=current, type_ignores=[])))
    return segments


def _replay(record: dict):
    """Replay the model-authored cells on the matching real backend."""
    metrics = record.get("metrics", {})
    backend_kind = metrics.get("backend") or record.get("backend") or "mujoco"
    task_family = metrics.get("task_family") or record.get("task_family")
    seed = int(metrics.get("seed", record.get("seed", 0)))
    staged = record.get("replay_cell_history")
    raw_cells = staged or record.get("cell_history") or []
    cell_groups = [[cell] for cell in raw_cells] if staged else [
        _split_replay_cell(cell) for cell in raw_cells
    ]
    if not raw_cells:
        raise RuntimeError("record has no cell_history to replay")

    from python.astra_embodied.backend import Ledger
    from python.astra_embodied.backend_factory import create_backend
    from python.astra_embodied.cell_sandbox import StatefulRobotCellSandbox
    from python.astra_embodied.robot_base import DualArmRobot

    backend = create_backend(task_family, seed=seed, backend=backend_kind,
                             record_video=True)
    robot = DualArmRobot(backend, ledger=Ledger())
    sandbox = StatefulRobotCellSandbox(robot)
    try:
        for cell_index, cell_stages in enumerate(cell_groups, start=1):
            for stage_index, code in enumerate(cell_stages, start=1):
                # Same session id for every stage: globals persist in the worker.
                outcome = sandbox.execute_cell("replay-session", code, timeout_s=30)
                # A recorded assertion can follow real primitive calls and be
                # repaired by a later model cell. Replay that history verbatim;
                # the final physical judge, not outcome.ok, decides acceptance.
                if outcome.outcome == "OUTCOME_UNKNOWN":
                    raise RuntimeError(
                        f"replay cell {cell_index} stage {stage_index} reached OUTCOME_UNKNOWN; replay stopped"
                    )
                if getattr(outcome, "exception", None) or getattr(outcome, "refused", None):
                    # The original cell stopped at this exception. Never execute
                    # its later replay stages; the next original cell may recover.
                    break
        if hasattr(backend, "_frames") and backend._frames:
            frames = list(backend._frames)
        else:
            primitives = getattr(backend, "_primitives", None)
            if primitives is None:
                toolkit = getattr(backend, "_toolkit", None)
                primitives = getattr(toolkit, "_primitives", None)
            if primitives is None:
                primitives = backend.primitives
            frames = list(primitives.frame_slice(0))
        judge = backend.verify_physical()
        return frames, judge, backend_kind
    finally:
        sandbox.close_all()


def compose_from_record(record_path, out_dir) -> dict:
    record_path = Path(record_path)
    record = json.loads(record_path.read_text())
    metrics = dict(record.get("metrics", {}))
    metrics.setdefault("task_family", record.get("task_family"))
    frames, judge, backend_kind = _replay(record)
    metrics["backend"] = backend_kind
    metrics["solved"] = judge.get("solved")
    frames = _duration_resample(frames, 15.0)
    tag = record_path.stem.replace("dual_", "")
    out_dir = Path(out_dir)

    raw_frames = [_watermark(_fit(_to_image(f), (1024, 1024)),
                             f"{backend_kind} | {metrics.get('task_family')} | seed={metrics.get('seed')} | {metrics.get('model')}")
                  for f in frames]
    raw = _write_mp4(raw_frames, out_dir / f"{tag}_raw_1024.mp4", fps=20)

    event_line = "M1 plan -> R0 panel -> sandbox cells -> verify"
    hud_frames = [_hud_frame(f, metrics, event_line, "SOLVED" if judge.get("solved") else "WITHHELD")
                  for f in frames]
    hud = _write_mp4(hud_frames, out_dir / f"{tag}_hud_demo.mp4", fps=20)

    keyframes = []
    for label, index in (("start", 0), ("mid", len(frames) // 2), ("end", len(frames) - 1)):
        image_path = out_dir / f"{tag}_{label}.png"
        _to_image(frames[index]).save(image_path)
        keyframes.append(str(image_path))
    return {"raw": raw, "hud": hud, "keyframes": keyframes,
            "native_frames": len(frames), "solved": judge.get("solved")}


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Compose ~15 s raw + HUD MP4 from a dual-kernel record")
    parser.add_argument("record", help="path to dual_*.json")
    parser.add_argument("--out", default=str(ROOT / "var" / "astra" / "embodied_live"))
    args = parser.parse_args()
    result = compose_from_record(args.record, args.out)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
