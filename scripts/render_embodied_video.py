#!/usr/bin/env python
"""Deterministic 3D + top-down simulation video renderer for persisted embodied traces.

Replays the recorded PYTHON_CELL actions from a live or golden trace JSON
(default: ``var/astra/embodied_live/live_maas_stack.json``) through the real
Tier-1 ARX-X5 NumPy kinematics backend + StatefulRobotCellSandbox, captures
every IK waypoint / gripper / home frame, and encodes an HD MP4 video via
local ``ffmpeg`` along with three keyframe PNG previews.

Usage:
    python scripts/render_embodied_video.py
    python scripts/render_embodied_video.py --input var/astra/embodied_live/live_maas_stack.json --output var/astra/embodied_live/live_maas_stack_replay.mp4
"""
from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from python.astra_embodied import kinematics_arx5 as kin
from python.astra_embodied.backend import Ledger
from python.astra_embodied.cell_sandbox import StatefulRobotCellSandbox
from python.astra_embodied.robot_base import DualArmRobot
from python.astra_embodied.sim_backend_cpu import BLOCK_H, CpuTabletopDualArmBackend, HOME_Q


WIDTH = 1280
HEIGHT = 720
FPS = 30


@dataclass
class FrameSnapshot:
    cell_index: int
    label: str
    step: int
    q: dict[str, np.ndarray]
    gripper: dict[str, float]
    holding: dict[str, str | None]
    objects: list[dict]
    judge: dict
    locate_target: str | None = None
    hold_frames: int = 1


class _HookedQDict(dict):
    """Triggers a snapshot whenever ``backend.q[arm] = ...`` is written."""

    def __init__(self, initial: dict[str, np.ndarray], on_write):
        super().__init__(initial)
        self._on_write = on_write
        self.enabled = True

    def __setitem__(self, key: str, value: np.ndarray) -> None:
        super().__setitem__(key, value)
        if self.enabled:
            self._on_write(key)


class RecordingBackend(CpuTabletopDualArmBackend):
    """Wraps CpuTabletopDualArmBackend without altering its kinematics or judge."""

    def __init__(self, task_family: str = "stack_blocks", *, seed: int = 0):
        super().__init__(task_family=task_family, seed=seed)
        self.snapshots: list[FrameSnapshot] = []
        self.current_cell = 0
        self.current_label = "Initial scene"
        self.q = _HookedQDict(dict(self.q), self._on_q_write)

    def _on_q_write(self, arm: str) -> None:
        self.record(f"move_to ({arm})", hold=1, override_holding_arm=arm)

    def record(
        self,
        label: str | None = None,
        *,
        hold: int = 1,
        locate_target: str | None = None,
        override_holding_arm: str | None = None,
    ) -> None:
        if label is not None:
            self.current_label = label
        objs = []
        for obj in self.objects.values():
            xyz = obj.xyz.copy()
            if override_holding_arm and obj.held_by == override_holding_arm:
                xyz = self._tcp(override_holding_arm).copy()
            objs.append({
                "object_id": obj.object_id,
                "color": obj.color,
                "xyz": xyz,
                "size": float(obj.size),
                "height": float(obj.height),
                "digit": obj.digit,
                "is_target": bool(obj.is_target),
                "held_by": obj.held_by,
            })
        self.snapshots.append(
            FrameSnapshot(
                cell_index=self.current_cell,
                label=self.current_label,
                step=int(self.steps),
                q={arm: self.q[arm].copy() for arm in kin.ARMS},
                gripper={arm: float(self.gripper[arm]) for arm in kin.ARMS},
                holding={arm: self.holding[arm] for arm in kin.ARMS},
                objects=objs,
                judge=self._judge(),
                locate_target=locate_target,
                hold_frames=max(1, int(hold)),
            )
        )

    def _set_gripper(self, d: dict):
        result = super()._set_gripper(d)
        cmd = d.get("cmd", "?")
        arm = d.get("arm", "left")
        held = result.get("holding")
        suffix = f" ({held})" if held else ""
        self.record(f"gripper {arm}: {cmd}{suffix}", hold=6)
        return result

    def _locate(self, d: dict):
        result = super()._locate(d)
        text = str(d.get("text", ""))
        self.record(f"locate('{text}')", hold=3, locate_target=text)
        return result

    def _home(self, d: dict):
        arm = d.get("arm")
        arms = kin.ARMS if arm == "both" else ((arm,) if arm in kin.ARMS else ())
        if arms:
            q_start = {name: self.q[name].copy() for name in arms}
            q_goal = np.asarray(HOME_Q, dtype=float)
            self.q.enabled = False
            try:
                for step_idx in range(1, 19):
                    alpha = step_idx / 18.0
                    for name in arms:
                        self.q[name] = (1.0 - alpha) * q_start[name] + alpha * q_goal
                        if self.holding[name]:
                            self.objects[self.holding[name]].xyz = self._tcp(name).copy()
                    self.record(f"home('{arm}')", hold=1)
            finally:
                self.q.enabled = True
        self.q.enabled = False
        try:
            result = super()._home(d)
        finally:
            self.q.enabled = True
        self.record(f"homed ('{arm}')", hold=12)
        return result


def _load_font(size: int, *, mono: bool = False) -> ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/cour.ttf"]
        if mono
        else ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


class TraceRenderer:
    """Renders 1280x720 RGB frames with 3D view, top-down cam, and governance HUD."""

    BLOCK_PALETTE = {
        "red": (224, 68, 58),
        "yellow": (235, 198, 56),
        "blue": (66, 128, 240),
        "green": (72, 180, 96),
        "gray": (160, 168, 178),
        "orange": (236, 144, 52),
    }

    def __init__(self, summary: dict, r0_reviews: list[dict], model_name: str):
        self.summary = summary
        self.r0_reviews = r0_reviews
        self.model_name = model_name
        self.font_title = _load_font(17)
        self.font_h2 = _load_font(15)
        self.font_body = _load_font(13)
        self.font_small = _load_font(12)
        self.font_mono = _load_font(13, mono=True)
        self.font_mono_sm = _load_font(11, mono=True)

        # 3D perspective camera (placed in front-right-above looking toward table center).
        self.vp3d = (20, 48, 800, 652)
        self.eye = np.array([0.52, -1.10, 1.46], dtype=float)
        target = np.array([-0.02, -0.12, 0.85], dtype=float)
        fwd = target - self.eye
        self.cam_fwd = fwd / np.linalg.norm(fwd)
        right = np.cross(self.cam_fwd, np.array([0.0, 0.0, 1.0]))
        self.cam_right = right / np.linalg.norm(right)
        self.cam_up = np.cross(self.cam_right, self.cam_fwd)
        self.focal = 720.0

        self.vp2d = (836, 48, 424, 304)
        self.hud = (836, 366, 424, 334)
        self.tcp_trail: list[np.ndarray] = []

    def _proj3d(self, p: np.ndarray) -> tuple[float, float, float] | None:
        d = p - self.eye
        zc = float(np.dot(d, self.cam_fwd))
        if zc <= 0.05:
            return None
        xc = float(np.dot(d, self.cam_right))
        yc = float(np.dot(d, self.cam_up))
        _, _, vw, vh = self.vp3d
        px = vw * 0.5 + (xc / zc) * self.focal
        py = vh * 0.52 - (yc / zc) * self.focal
        return px, py, zc

    def _proj2d(self, xy: np.ndarray | tuple[float, float]) -> tuple[int, int]:
        _, _, vw, vh = self.vp2d
        # Span covers bases at y=-0.45 down to -0.55 cleanly inside top-down box
        center_x, center_y = 0.0, -0.18
        span_x, span_y = 1.02, 0.78
        px = vw * 0.5 + ((float(xy[0]) - center_x) / span_x) * vw
        py = vh * 0.54 - ((float(xy[1]) - center_y) / span_y) * vh
        return int(round(px)), int(round(py))

    @staticmethod
    def _shade(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
        return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)

    def _draw_table(self, draw: ImageDraw.ImageDraw) -> None:
        z_top = kin.TABLE_Z
        z_bot = kin.TABLE_Z - 0.032
        x0, x1 = -0.58, 0.58
        y0, y1 = -0.52, 0.42
        corners_top = [
            np.array([x0, y0, z_top]),
            np.array([x1, y0, z_top]),
            np.array([x1, y1, z_top]),
            np.array([x0, y1, z_top]),
        ]
        corners_bot = [np.array([p[0], p[1], z_bot]) for p in corners_top]
        pt = [self._proj3d(p) for p in corners_top]
        pb = [self._proj3d(p) for p in corners_bot]
        if all(pt) and all(pb):
            # Front and right apron thicknesses
            draw.polygon([(pt[0][0], pt[0][1]), (pt[1][0], pt[1][1]), (pb[1][0], pb[1][1]), (pb[0][0], pb[0][1])],
                         fill=(28, 34, 44), outline=(52, 62, 78))
            draw.polygon([(pt[1][0], pt[1][1]), (pt[2][0], pt[2][1]), (pb[2][0], pb[2][1]), (pb[1][0], pb[1][1])],
                         fill=(22, 27, 36), outline=(52, 62, 78))
            draw.polygon([(p[0], p[1]) for p in pt], fill=(38, 46, 58), outline=(74, 88, 108))

        # Metric grid (0.10m)
        for gx in np.arange(-0.50, 0.51, 0.10):
            p_a, p_b = self._proj3d(np.array([gx, y0, z_top])), self._proj3d(np.array([gx, y1, z_top]))
            if p_a and p_b:
                draw.line((p_a[0], p_a[1], p_b[0], p_b[1]), fill=(52, 61, 76), width=1)
        for gy in np.arange(-0.50, 0.41, 0.10):
            p_a, p_b = self._proj3d(np.array([x0, gy, z_top])), self._proj3d(np.array([x1, gy, z_top]))
            if p_a and p_b:
                draw.line((p_a[0], p_a[1], p_b[0], p_b[1]), fill=(52, 61, 76), width=1)

        # Target stack pad at (0.0, 0.05, z_top)
        pad = 0.042
        pad_pts = [
            self._proj3d(np.array([-pad, 0.05 - pad, z_top + 0.001])),
            self._proj3d(np.array([pad, 0.05 - pad, z_top + 0.001])),
            self._proj3d(np.array([pad, 0.05 + pad, z_top + 0.001])),
            self._proj3d(np.array([-pad, 0.05 + pad, z_top + 0.001])),
        ]
        if all(pad_pts):
            draw.polygon([(p[0], p[1]) for p in pad_pts], fill=(42, 68, 62), outline=(66, 214, 148))

    def _collect_primitives(self, snap: FrameSnapshot) -> list[tuple[float, callable]]:
        """Collect all 3D polygons & arm segments for exact back-to-front depth sorting."""
        items: list[tuple[float, callable]] = []

        # 1. Blocks as 6-face shaded 3D boxes (cull back-facing polygons via camera dot)
        for obj in snap.objects:
            cx, cy, cz = float(obj["xyz"][0]), float(obj["xyz"][1]), float(obj["xyz"][2])
            hs = float(obj["size"]) * 0.5
            hh = float(obj["height"]) * 0.5
            base_col = self.BLOCK_PALETTE.get(obj["color"], (190, 190, 190))

            # Shadow on tabletop
            if cz - hh > kin.TABLE_Z + 0.002:
                sh = [
                    self._proj3d(np.array([cx - hs, cy - hs, kin.TABLE_Z + 0.001])),
                    self._proj3d(np.array([cx + hs, cy - hs, kin.TABLE_Z + 0.001])),
                    self._proj3d(np.array([cx + hs, cy + hs, kin.TABLE_Z + 0.001])),
                    self._proj3d(np.array([cx - hs, cy + hs, kin.TABLE_Z + 0.001])),
                ]
                if all(sh):
                    avg_z = sum(p[2] for p in sh) / 4.0 + 0.20
                    poly = [(p[0], p[1]) for p in sh]
                    items.append((avg_z, lambda d, poly=poly: d.polygon(poly, fill=(22, 26, 34))))

            verts = [
                np.array([cx - hs, cy - hs, cz - hh]),  # 0
                np.array([cx + hs, cy - hs, cz - hh]),  # 1
                np.array([cx + hs, cy + hs, cz - hh]),  # 2
                np.array([cx - hs, cy + hs, cz - hh]),  # 3
                np.array([cx - hs, cy - hs, cz + hh]),  # 4
                np.array([cx + hs, cy - hs, cz + hh]),  # 5
                np.array([cx + hs, cy + hs, cz + hh]),  # 6
                np.array([cx - hs, cy + hs, cz + hh]),  # 7
            ]
            faces = [
                ((4, 5, 6, 7), np.array([0.0, 0.0, 1.0]), 1.05),   # top
                ((0, 1, 5, 4), np.array([0.0, -1.0, 0.0]), 0.88),  # front (-Y)
                ((1, 2, 6, 5), np.array([1.0, 0.0, 0.0]), 0.78),   # right (+X)
                ((3, 0, 4, 7), np.array([-1.0, 0.0, 0.0]), 0.72),  # left (-X)
                ((2, 3, 7, 6), np.array([0.0, 1.0, 0.0]), 0.65),   # back (+Y)
            ]
            for idxs, normal, shade_f in faces:
                face_center = sum(verts[i] for i in idxs) / 4.0
                if float(np.dot(normal, self.eye - face_center)) <= 0.0:
                    continue
                pts3 = [self._proj3d(verts[i]) for i in idxs]
                if not all(pts3):
                    continue
                depth = sum(p[2] for p in pts3) / 4.0
                poly = [(p[0], p[1]) for p in pts3]
                fill_col = self._shade(base_col, shade_f)
                outline_col = (245, 250, 255) if (
                    snap.locate_target and obj["color"] in snap.locate_target.lower()
                ) else self._shade(base_col, 0.45)
                items.append((depth, lambda d, poly=poly, f=fill_col, o=outline_col: d.polygon(poly, fill=f, outline=o)))

        # 2. Both 6-DOF ARX-X5 articulated robot arms
        arm_styles = {
            "left": {"link": (56, 198, 232), "joint": (228, 248, 255), "base": (36, 128, 158)},
            "right": {"link": (118, 134, 162), "joint": (196, 206, 224), "base": (68, 80, 102)},
        }
        for arm in kin.ARMS:
            style = arm_styles[arm]
            base_xyz = np.array(kin.BASES[arm][0], dtype=float)
            fr = kin.frames(arm, snap.q[arm])
            end_pose = fr[-1]
            tcp_pos = kin.tcp(end_pose)
            pts = [base_xyz] + [t[:3, 3] for t in fr] + [tcp_pos]
            widths = [11, 10, 9, 8, 7, 6, 5]
            for idx in range(len(pts) - 1):
                p0, p1 = self._proj3d(pts[idx]), self._proj3d(pts[idx + 1])
                if not (p0 and p1):
                    continue
                depth = 0.5 * (p0[2] + p1[2])
                w = widths[min(idx, len(widths) - 1)]
                items.append((depth, lambda d, a=p0, b=p1, w=w, c=style["link"]: (
                    d.line((a[0], a[1], b[0], b[1]), fill=(18, 22, 28), width=w + 3),
                    d.line((a[0], a[1], b[0], b[1]), fill=c, width=w),
                )))
                items.append((p0[2] - 0.002, lambda d, a=p0, r=max(4, w // 2 + 1), c=style["joint"], bc=style["base"]: (
                    d.ellipse((a[0] - r, a[1] - r, a[0] + r, a[1] + r), fill=c if idx > 0 else bc, outline=(18, 22, 28))
                )))

            # Parallel gripper jaws along link6 Y-axis
            jaw_half = 0.006 + 0.036 * snap.gripper[arm]
            jaw_dir = end_pose[:3, 1]
            grip_fwd = end_pose[:3, 0] * 0.028
            for sign in (-1.0, 1.0):
                j_root = tcp_pos - grip_fwd + sign * jaw_half * jaw_dir
                j_tip = tcp_pos + 0.008 * end_pose[:3, 0] + sign * jaw_half * jaw_dir
                p0, p1 = self._proj3d(j_root), self._proj3d(j_tip)
                if p0 and p1:
                    depth = 0.5 * (p0[2] + p1[2]) - 0.001
                    items.append((depth, lambda d, a=p0, b=p1: d.line((a[0], a[1], b[0], b[1]), fill=(242, 246, 252), width=4)))

        items.sort(key=lambda pair: pair[0], reverse=True)
        return items

    def render(self, snap: FrameSnapshot) -> bytes:
        img = Image.new("RGB", (WIDTH, HEIGHT), (14, 18, 25))
        draw = ImageDraw.Draw(img)

        # Top banner
        draw.rectangle((0, 0, WIDTH, 40), fill=(20, 26, 36))
        draw.line((0, 40, WIDTH, 40), fill=(48, 60, 78), width=1)
        draw.text(
            (20, 11),
            f"ZYGOS-EMBODIED · AGENTARTS SIMULATION REPLAY   |   Model: {self.model_name}   |   Task: stack_blocks (seed=0)",
            fill=(230, 238, 248),
            font=self.font_title,
        )
        draw.text((WIDTH - 210, 12), f"Cell {snap.cell_index}  ·  Step {snap.step:03d}", fill=(120, 224, 245), font=self.font_mono)

        # Left 3D viewport rendered on an isolated surface so geometry never bleeds
        vx, vy, vw, vh = self.vp3d
        img3d = Image.new("RGB", (vw, vh), (20, 25, 34))
        d3 = ImageDraw.Draw(img3d)
        self._draw_table(d3)

        # Update left-arm TCP trail
        tcp_left = kin.tcp(kin.fk("left", snap.q["left"]))
        if not self.tcp_trail or float(np.linalg.norm(tcp_left - self.tcp_trail[-1])) > 0.003:
            self.tcp_trail.append(tcp_left.copy())
            if len(self.tcp_trail) > 45:
                self.tcp_trail.pop(0)
        for i in range(1, len(self.tcp_trail)):
            p0, p1 = self._proj3d(self.tcp_trail[i - 1]), self._proj3d(self.tcp_trail[i])
            if p0 and p1:
                alpha = 0.25 + 0.75 * (i / len(self.tcp_trail))
                col = (int(40 * alpha), int(185 * alpha), int(225 * alpha))
                d3.line((p0[0], p0[1], p1[0], p1[1]), fill=col, width=2)

        for _, draw_fn in self._collect_primitives(snap):
            draw_fn(d3)

        d3.rectangle((12, 10, 390, 36), fill=(15, 20, 28), outline=(56, 72, 96))
        d3.text((20, 15), f"3D ARX-X5 View  ·  {snap.label[:40]}", fill=(196, 224, 246), font=self.font_small)
        d3.rectangle((0, 0, vw - 1, vh - 1), outline=(52, 64, 84))
        img.paste(img3d, (vx, vy))

        # Right-top 2D Top-Down viewport rendered on its own clipped surface
        tx, ty, tw, th = self.vp2d
        img2d = Image.new("RGB", (tw, th), (22, 28, 38))
        d2 = ImageDraw.Draw(img2d)
        d2.text((12, 8), "Top-Down Workspace (cam_head metric projection)", fill=(185, 204, 228), font=self.font_small)
        pad_a, pad_b = self._proj2d((-0.04, 0.01)), self._proj2d((0.04, 0.09))
        gx, gy = self._proj2d((0.0, 0.05))
        d2.rectangle((min(pad_a[0], pad_b[0]), min(pad_a[1], pad_b[1]), max(pad_a[0], pad_b[0]), max(pad_a[1], pad_b[1])),
                     fill=(34, 58, 54), outline=(66, 214, 148))
        d2.line((gx - 8, gy, gx + 8, gy), fill=(66, 214, 148), width=1)
        d2.line((gx, gy - 8, gx, gy + 8), fill=(66, 214, 148), width=1)

        for arm, col in (("right", (118, 134, 162)), ("left", (56, 198, 232))):
            pts2d = [self._proj2d(np.array(kin.BASES[arm][0])[:2])]
            fr = kin.frames(arm, snap.q[arm])
            pts2d.extend(self._proj2d(t[:2, 3]) for t in fr)
            pts2d.append(self._proj2d(kin.tcp(fr[-1])[:2]))
            for i in range(len(pts2d) - 1):
                d2.line((*pts2d[i], *pts2d[i + 1]), fill=col, width=4 if i < 4 else 3)
            tip2 = pts2d[-1]
            d2.ellipse((tip2[0] - 4, tip2[1] - 4, tip2[0] + 4, tip2[1] + 4), fill=(242, 248, 255))

        for obj in sorted(snap.objects, key=lambda o: float(o["xyz"][2])):
            bx, by = self._proj2d(obj["xyz"][:2])
            r = 11
            col = self.BLOCK_PALETTE.get(obj["color"], (200, 200, 200))
            d2.rectangle((bx - r, by - r, bx + r, by + r), fill=col, outline=(245, 248, 252))
            d2.text((bx - 4, by - 7), obj["color"][0].upper(), fill=(14, 18, 24), font=self.font_mono_sm)

        d2.rectangle((0, 0, tw - 1, th - 1), outline=(52, 64, 84))
        img.paste(img2d, (tx, ty))

        # Right-bottom Governance & Telemetry HUD
        hx, hy, hw, hh = self.hud
        draw.rectangle((hx, hy, hx + hw, hy + hh), fill=(20, 25, 34), outline=(52, 64, 84))
        draw.text((hx + 14, hy + 10), "AgentArts Governance & Verification HUD", fill=(224, 234, 248), font=self.font_h2)
        draw.line((hx + 12, hy + 34, hx + hw - 12, hy + 34), fill=(46, 56, 74), width=1)

        # R0 badges
        y_cur = hy + 42
        draw.text((hx + 14, y_cur), f"R0 3-Panel Safety Gate (rev=0, zero retries):", fill=(154, 174, 198), font=self.font_small)
        y_cur += 19
        for idx, rev in enumerate(self.r0_reviews[:3]):
            role_short = {"SCENE_GROUNDING": "GROUND", "KINEMATIC_SAFETY": "KINEM", "SKILL_MCP_COVERAGE": "SKILL"}.get(rev["role"], rev["role"])
            bx0 = hx + 14 + idx * 134
            ok = rev.get("verdict") == "PASS"
            bg = (28, 74, 56) if ok else (92, 36, 38)
            bd = (66, 214, 148) if ok else (240, 88, 88)
            draw.rectangle((bx0, y_cur, bx0 + 126, y_cur + 22), fill=bg, outline=bd)
            draw.text((bx0 + 8, y_cur + 4), f"{role_short}: {rev.get('verdict')}", fill=(235, 248, 240), font=self.font_mono_sm)

        # Telemetry
        y_cur += 34
        held = snap.holding.get("left") or "None"
        grip_l = snap.gripper.get("left", 0.0)
        draw.text((hx + 14, y_cur), f"Left TCP : ({tcp_left[0]:+.3f}, {tcp_left[1]:+.3f}, {tcp_left[2]:+.3f})", fill=(125, 222, 244), font=self.font_mono)
        y_cur += 20
        draw.text((hx + 14, y_cur), f"Gripper  : open={grip_l:.2f}   holding={held}", fill=(208, 220, 236), font=self.font_mono)
        y_cur += 20
        draw.text((hx + 14, y_cur), f"Action   : {snap.label[:38]}", fill=(236, 210, 128), font=self.font_mono)

        # Block & Judge obligations
        y_cur += 28
        draw.line((hx + 12, y_cur, hx + hw - 12, y_cur), fill=(46, 56, 74), width=1)
        y_cur += 8
        draw.text((hx + 14, y_cur), "Physical Obligations Closure:", fill=(154, 174, 198), font=self.font_small)
        y_cur += 20
        placements = {p["object_id"]: p for p in snap.judge.get("placements", [])}
        checks = [
            ("Red Block -> (0.00, 0.05, 0.785)", placements.get("red block", {}).get("closed", False), placements.get("red block", {}).get("deviation_m")),
            ("Yellow Block -> (0.00, 0.05, 0.825)", placements.get("yellow block", {}).get("closed", False), placements.get("yellow block", {}).get("deviation_m")),
            ("Blue Block -> (0.00, 0.05, 0.865)", placements.get("blue block", {}).get("closed", False), placements.get("blue block", {}).get("deviation_m")),
            ("Arms Homed & Grippers Open", bool(snap.judge.get("arms_homed") and snap.judge.get("grippers_open")), None),
        ]
        for label, ok, dev in checks:
            dot_col = (72, 224, 148) if ok else (94, 108, 128)
            draw.ellipse((hx + 16, y_cur + 3, hx + 25, y_cur + 12), fill=dot_col)
            dev_txt = f"  ({dev * 100:.2f} cm)" if dev is not None else ""
            draw.text((hx + 34, y_cur), f"{label}{dev_txt}", fill=(224, 246, 234) if ok else (168, 180, 198), font=self.font_mono_sm)
            y_cur += 20

        # Final banner
        y_cur += 8
        phys_ok = bool(snap.judge.get("solved"))
        banner_bg = (26, 78, 56) if phys_ok else (30, 38, 52)
        banner_bd = (72, 224, 148) if phys_ok else (68, 84, 110)
        draw.rectangle((hx + 14, y_cur, hx + hw - 14, y_cur + 44), fill=banner_bg, outline=banner_bd)
        status_txt = "PHYSICAL VERIFY: SOLVED (7/7 OBLIGATIONS)" if phys_ok else "EXECUTING PLAN IN TIER-1 SANDBOX..."
        draw.text((hx + 24, y_cur + 6), status_txt, fill=(140, 250, 196) if phys_ok else (188, 206, 232), font=self.font_mono)
        draw.text((hx + 24, y_cur + 24), "Live run note: halted at max_turns on repeated verify -> WITHHELD", fill=(166, 184, 206), font=self.font_mono_sm)

        return img.tobytes()


def replay_and_render(input_path: Path, output_path: Path) -> dict:
    payload = json_load(input_path)
    events = payload.get("events", [])
    summary = payload.get("summary", {})
    r0_reviews = [e for e in events if e.get("kind") == "R0_REVIEW"]

    cells = [e for e in events if e.get("kind") == "PYTHON_CELL"]
    # Replay up through the cell that achieved solved=True (cells 1..3), or all cells.
    replay_cells: list[dict] = []
    for c in cells:
        replay_cells.append(c)
        if c.get("cell") == 3 or (isinstance(c.get("stdout"), str) and "done flag" in c.get("stdout", "")):
            break

    backend = RecordingBackend(task_family="stack_blocks", seed=0)
    robot = DualArmRobot(backend, ledger=Ledger())
    sandbox = StatefulRobotCellSandbox(robot)
    backend.record("Initial workspace (seed=0)", hold=18)

    try:
        for cell in replay_cells:
            backend.current_cell = int(cell.get("cell", len(replay_cells)))
            backend.current_label = f"Executing Cell {backend.current_cell}"
            res = sandbox.execute_cell("replay-1", cell["code"], timeout_s=20)
            if not res.ok:
                raise RuntimeError(f"cell {backend.current_cell} failed: refused={res.refused} exc={res.exception}")
    finally:
        sandbox.close_all()

    backend.record("Physical verification complete", hold=48)
    judge = backend.verify_physical()

    ffmpeg_exe = shutil.which("ffmpeg")
    if not ffmpeg_exe:
        raise RuntimeError("ffmpeg executable not found on PATH")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    renderer = TraceRenderer(summary, r0_reviews, model_name="deepseek-v4.1-flash-1017")
    cmd = [
        ffmpeg_exe,
        "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{WIDTH}x{HEIGHT}",
        "-r", str(FPS),
        "-i", "-",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-crf", "18",
        "-movflags", "+faststart",
        str(output_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    total_video_frames = 0
    rendered_cache: list[bytes] = []
    try:
        assert proc.stdin is not None
        for snap in backend.snapshots:
            raw = renderer.render(snap)
            rendered_cache.append(raw)
            for _ in range(snap.hold_frames):
                proc.stdin.write(raw)
                total_video_frames += 1
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"ffmpeg failed (exit={ret}): {stderr[-500:]}")
    finally:
        if proc.poll() is None:
            proc.kill()

    # Save 3 representative keyframes (start, mid, end) for visual inspection.
    key_indices = (0, len(rendered_cache) // 2, len(rendered_cache) - 1)
    key_names = ("start", "mid", "end")
    key_paths = []
    for name, idx in zip(key_names, key_indices):
        kp = output_path.parent / f"{output_path.stem}_{name}.png"
        Image.frombytes("RGB", (WIDTH, HEIGHT), rendered_cache[idx]).save(kp, format="PNG")
        key_paths.append(str(kp))

    return {
        "snapshots": len(backend.snapshots),
        "video_frames": total_video_frames,
        "duration_s": round(total_video_frames / FPS, 2),
        "judge_solved": bool(judge.get("solved")),
        "arms_homed": bool(judge.get("arms_homed")),
        "output": str(output_path),
        "keyframes": key_paths,
    }


def json_load(path: Path) -> dict:
    import json
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Render an embodied simulation trace to HD MP4.")
    parser.add_argument("--input", default="var/astra/embodied_live/live_maas_stack.json")
    parser.add_argument("--output", default="var/astra/embodied_live/live_maas_stack_replay.mp4")
    args = parser.parse_args()
    in_path = (ROOT / args.input) if not Path(args.input).is_absolute() else Path(args.input)
    out_path = (ROOT / args.output) if not Path(args.output).is_absolute() else Path(args.output)
    report = replay_and_render(in_path, out_path)
    import json
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["judge_solved"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
