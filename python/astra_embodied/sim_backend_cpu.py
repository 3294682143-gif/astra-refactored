# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Tier-1 lightweight CPU tabletop dual-arm simulation backend.

Kinematics-level deterministic simulation in pure NumPy: no mesh assets, no
GPU, no simulator dependency (see 融合工作日志.md for the documented deviation
from PyBullet).  Motions are solved with the real ARX-X5 FK/IK/line_path;
grasp, placement, collision and the authoritative success judge are geometric
predicates.  The judge mirrors the benchmark contract: every target within
1.5 cm, non-target objects untouched, both arms homed, grippers open > 0.8.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

import numpy as np

from . import kinematics_arx5 as kin

HOME_Q = (0.0,) * 6
OPENING = 0.85
GRASP_XY_TOL = 0.032
GRASP_Z_TOL = 0.06
NON_TARGET_TOL = 0.02
TARGET_TOL = 0.015
BLOCK_H = 0.04
COLORS = {"red": (220, 60, 50), "yellow": (230, 200, 60), "blue": (60, 90, 220),
          "green": (70, 170, 90), "gray": (150, 150, 150), "orange": (235, 140, 50)}
COLOR_WORDS = tuple(COLORS)


@dataclass
class SceneObject:
    object_id: str
    kind: str
    color: str
    xyz: np.ndarray
    yaw: float = 0.0
    size: float = 0.04
    height: float = BLOCK_H
    digit: int | None = None
    is_target: bool = True
    held_by: str | None = None


@dataclass
class _Target:
    xyz: tuple[float, float, float]


class CpuTabletopDualArmBackend:
    """Backend protocol implementation for the Tier-1 CPU simulation."""

    def __init__(self, task_family: str = "stack_blocks", *, seed: int = 0,
                 instruction: str = "", max_steps: int = 4000):
        self.rng = np.random.default_rng(seed)
        self.task_family = task_family
        # Let each task initializer expose its generated public instruction.
        self.instruction = instruction
        self.max_steps = max_steps
        self.q = {arm: np.asarray(HOME_Q, dtype=float) for arm in kin.ARMS}
        self.gripper = {arm: OPENING for arm in kin.ARMS}
        self.holding: dict[str, str | None] = {arm: None for arm in kin.ARMS}
        self.objects: dict[str, SceneObject] = {}
        self.targets: dict[str, _Target] = {}
        self.initial_xyz: dict[str, np.ndarray] = {}
        self.equation: dict[str, int] | None = None
        self.steps = 0
        self.terminated = False
        self._cancelled = False
        self._init_task()
        if not self.instruction:
            self.instruction = f"{task_family} (seed {seed})"
        for obj in self.objects.values():
            self.initial_xyz[obj.object_id] = obj.xyz.copy()

    # -- task initializers ----------------------------------------------------

    def _scatter(self, count: int, *, x_range=(-0.22, 0.22), y_range=(-0.12, 0.22), arm: str = "left"):
        spots = []
        attempts = 0
        while len(spots) < count and attempts < 400:
            attempts += 1
            xy = (float(self.rng.uniform(*x_range)), float(self.rng.uniform(*y_range)))
            if not all(math.dist(xy, other) > 0.09 for other in spots):
                continue
            if not self._grasp_reachable(xy, arm=arm):
                continue
            spots.append(xy)
        if len(spots) < count:  # deterministic fallback on a verified-safe grid
            for xy in ((-0.12, -0.05), (0.0, -0.05), (0.12, -0.05), (-0.12, 0.03),
                       (0.0, 0.03), (-0.18, -0.05), (0.06, -0.12), (-0.06, -0.12),
                       (-0.18, 0.03), (-0.06, 0.03)):
                if len(spots) >= count:
                    break
                if all(math.dist(xy, other) > 0.09 for other in spots):
                    spots.append(xy)
        return spots

    @staticmethod
    def _grasp_reachable(xy, arm: str = "left") -> bool:
        """Candidate layouts must be graspable by the arm that will actually pick
        them: IK-verified at the grasp pose and the 10 cm transit above it
        (pitch 45, the two strong seeds), evaluated against that arm's base."""
        for z in (kin.TABLE_Z + BLOCK_H, kin.TABLE_Z + BLOCK_H + 0.10):
            target = np.eye(4)
            target[:3, :3] = kin.orientation(45.0, 0.0, 0.0)
            target[:3, 3] = (xy[0], xy[1], z)
            for seed in (HOME_Q, (0.0, 0.6, 0.8, 0.0, 0.6, 0.0)):
                result = kin.solve(arm, target, seed)
                if result.ok and not result.collides:
                    break
            else:
                return False
        return True

    def _add_block(self, object_id, color, xy, *, digit=None, kind="block", is_target=True):
        self.objects[object_id] = SceneObject(
            object_id=object_id, kind=kind, color=color,
            xyz=np.array([xy[0], xy[1], kin.TABLE_Z + BLOCK_H / 2]),
            digit=digit, is_target=is_target,
        )

    def _init_task(self) -> None:
        if self.task_family == "stack_blocks":
            spots = self._scatter(3)
            for (color, xy), layer in zip(zip(("red", "yellow", "blue"), spots), range(3)):
                self._add_block(f"{color} block", color, xy)
                self.targets[f"{color} block"] = _Target(
                    (0.0, 0.05, kin.TABLE_Z + BLOCK_H / 2 + layer * BLOCK_H))
        elif self.task_family == "align_blocks":
            # 抓放同侧：三个目标位 x=-0.06/0.0/0.06 均落在左臂可达域（seed=3 实测
            # 左臂能覆盖到 x≈0.10），因此散点也约束在左区与中央，避免"左区散点
            # + 右区目标"导致的跨区分配 IK 不可达。
            spots = self._scatter(3, x_range=(-0.20, 0.02), arm="left")
            for index, xy in enumerate(spots):
                object_id = f"block {index + 1}"
                self._add_block(object_id, "gray", xy)
                self.targets[object_id] = _Target(
                    (-0.06 + 0.06 * index, 0.0, kin.TABLE_Z + BLOCK_H / 2))
            for index in range(3):
                self._add_block(f"cluster {index + 1}", "orange",
                                (0.28 + 0.05 * index, 0.24), is_target=False)
        elif self.task_family == "solve_equation":
            # The scene contains one block for each digit 0..9. Rejection-sample
            # impossible multi-digit answers without changing already-valid seeds.
            while True:
                a = int(self.rng.integers(2, 9))
                c = int(self.rng.integers(a + 1, 15))
                answer = c - a
                if 0 <= answer <= 9:
                    break
            self.equation = {"a": a, "c": c, "answer": answer}
            self.instruction = self.instruction or f"{a} + ? = {c}: place the answer digit in the slot"
            # 抓放同侧：目标孔位 x=0.05 在左臂可达域（与 align 的 x=0.06 同侧），
            # 因此 10 个 digit 都散在左区与中央，使左臂对所有 digit 可抓可放。
            spots = self._scatter(10, x_range=(-0.30, 0.02), arm="left")
            for digit, xy in enumerate(spots):
                self._add_block(f"digit {digit}", "blue", xy, digit=digit,
                                is_target=(digit == answer))
            self.targets[f"digit {answer}"] = _Target(
                (0.05, 0.0, kin.TABLE_Z + BLOCK_H / 2))
        elif self.task_family == "insert_peg_slot":
            # 精密插装：销钉入孔（目标孔位即插装坐标，孔位标记不占物理对象）。
            self._add_block("peg", "gray", self._scatter(1)[0], kind="peg")
            self.targets["peg"] = _Target((0.0, 0.05, kin.TABLE_Z + BLOCK_H / 2))
        elif self.task_family == "organize_table":
            # 长程分拣归位：工具入盒（左）、耗材入盘（右），同区不同点防重叠。
            # 抓放同侧（与 count_and_sort 同原则）：tool 散左区由左臂抓放、
            # supply 散右区由右臂抓放，避免跨区分配的几何不可达。
            tool_spots = self._scatter(2, x_range=(-0.20, -0.04), arm="left")
            supply_spots = self._scatter(2, x_range=(0.04, 0.20), arm="right")
            for index, xy in enumerate(tool_spots):
                object_id = f"tool {index + 1}"
                self._add_block(object_id, "blue", xy, kind="tool")
                self.targets[object_id] = _Target(
                    (-0.14 + 0.05 * index, 0.05, kin.TABLE_Z + BLOCK_H / 2))
            for index, xy in enumerate(supply_spots):
                object_id = f"supply {index + 1}"
                self._add_block(object_id, "green", xy, kind="supply")
                self.targets[object_id] = _Target(
                    (0.10 + 0.05 * index, 0.05, kin.TABLE_Z + BLOCK_H / 2))
        elif self.task_family == "count_and_sort":
            # 计数分拣：奇数入左盘、偶数入右盘（0 为偶数）。
            # 双臂工作区约束：抓取位置与目标必须同侧——奇数块散点也在左区
            # （左臂同侧抓放），偶数块散点在右区（右臂同侧抓放），避免跨区
            # 搬运的几何不可达；可达性校验按实际抓取手臂进行。
            odd_spots = self._scatter(3, x_range=(-0.20, -0.04), arm="left")
            even_spots = self._scatter(3, x_range=(0.04, 0.20), arm="right")
            for index, xy in enumerate(odd_spots):
                digit = (1, 3, 5)[index]
                self._add_block(f"digit {digit}", "blue", xy, digit=digit)
                self.targets[f"digit {digit}"] = _Target(
                    (-0.12, 0.02 + 0.03 * index, kin.TABLE_Z + BLOCK_H / 2))
            for index, xy in enumerate(even_spots):
                digit = (0, 2, 4)[index]
                self._add_block(f"digit {digit}", "blue", xy, digit=digit)
                self.targets[f"digit {digit}"] = _Target(
                    (0.12, 0.02 + 0.03 * index, kin.TABLE_Z + BLOCK_H / 2))
        else:
            raise ValueError(f"unknown task_family {self.task_family!r}")

    # -- state helpers ----------------------------------------------------------

    def _tcp(self, arm: str) -> np.ndarray:
        return kin.tcp(kin.fk(arm, self.q[arm]))

    def _envelope(self) -> dict:
        return {
            "joints": {arm: [float(v) for v in self.q[arm]] for arm in kin.ARMS},
            "tcp": {arm: [float(v) for v in self._tcp(arm)] for arm in kin.ARMS},
            "gripper": {arm: float(self.gripper[arm]) for arm in kin.ARMS},
            "task": self.instruction,
            "step": self.steps,
            "terminated": self.terminated,
            "truncated": self.steps >= self.max_steps,
        }

    def _arms_homed(self) -> bool:
        return all(float(np.max(np.abs(self.q[arm]))) < 0.01 for arm in kin.ARMS)

    # -- Backend protocol ---------------------------------------------------

    def execute_tool(self, name: str, input_dict: dict):
        handler = {
            "view_env_state": lambda d: self._envelope(),
            "move_to": self._move_to,
            "set_gripper": self._set_gripper,
            "home": self._home,
            "locate": self._locate,
            "back_project": self._back_project,
        }.get(name)
        if handler is None:
            return {"error": f"unknown tool {name!r}"}
        return handler(input_dict)

    def solved(self) -> bool:
        if self._judge()["solved"]:
            self.terminated = True
        return self.terminated

    def artifact(self, name: str, step: int = -1) -> bytes:
        if name.startswith("rgb_"):
            camera = name[len("rgb_"):].rsplit("_", 1)[0]
            resolution = "low" if name.endswith("_low.png") else "high"
            return self._render_png(camera, resolution)
        if name.startswith("world_"):
            resolution = "low" if name.endswith("_low.npz") else "high"
            return self._render_world_map(resolution)
        raise ValueError(f"unknown artifact {name!r}")

    def env_steps(self) -> int:
        return self.steps

    def cancel(self) -> None:
        self._cancelled = True

    # -- primitives ------------------------------------------------------------

    def _move_to(self, d: dict):
        arm = d.get("arm")
        if arm not in kin.ARMS:
            return {"error": f"arm must be left|right, got {arm!r}"}
        xyz = d.get("xyz")
        if not isinstance(xyz, (list, tuple)) or len(xyz) != 3:
            return {"error": "xyz must be a 3-vector"}
        target = np.eye(4)
        target[:3, :3] = kin.orientation(float(d.get("pitch", 90.0)),
                                         float(d.get("yaw", 0.0)), float(d.get("roll", 0.0)))
        target[:3, 3] = [float(v) for v in xyz]
        if "gripper" in d:
            self.gripper[arm] = float(d["gripper"])
        path = d.get("path", "line")
        if path == "line":
            waypoints, reason = kin.line_path(arm, self.q[arm], target)
            if reason:
                return {"ok": False, "reason": reason, "collides": "table" in reason,
                        "final_dist_m": float(np.linalg.norm(target[:3, 3] - self._tcp(arm))),
                        "steps_used": 0, "evidence_tier": "EXACT_KINEMATIC"}
        elif path == "direct":
            result = kin.best_solution(arm, target, self.q[arm])
            if not result.ok:
                return {"ok": False, "reason": "ik_unreachable", "collides": result.collides,
                        "violations": kin.clearance_violations(arm, result.q),
                        "final_dist_m": result.pos_err_m, "steps_used": 0,
                        "evidence_tier": "EXACT_KINEMATIC"}
            waypoints = [result.q]
        else:
            return {"error": f"path must be line|direct, got {path!r}"}
        for waypoint in waypoints:
            self.q[arm] = np.asarray(waypoint, dtype=float)
            self.steps += 1
            if self.holding[arm]:
                self.objects[self.holding[arm]].xyz = self._tcp(arm).copy()
        dist = float(np.linalg.norm(target[:3, 3] - self._tcp(arm)))
        return {"ok": True, "final_dist_m": dist, "steps_used": len(waypoints),
                "evidence_tier": "EXACT_KINEMATIC"}

    def _set_gripper(self, d: dict):
        arm = d.get("arm")
        if arm not in kin.ARMS:
            return {"error": f"arm must be left|right, got {arm!r}"}
        cmd = d.get("cmd")
        tcp = self._tcp(arm)
        if cmd == "close":
            best, best_dist = None, GRASP_XY_TOL
            for obj in self.objects.values():
                if obj.held_by is not None:
                    continue
                top = obj.xyz + np.array([0.0, 0.0, obj.height / 2])
                xy_dist = float(np.linalg.norm(tcp[:2] - top[:2]))
                if xy_dist < best_dist and abs(tcp[2] - top[2]) < GRASP_Z_TOL:
                    best, best_dist = obj, xy_dist
            if best is not None:
                self.holding[arm] = best.object_id
                best.held_by = arm
                best.xyz = tcp.copy()
                self.gripper[arm] = max(0.0, min(1.0, (best.size - 0.0023) / 0.1091))
            else:
                self.gripper[arm] = 0.0
        elif cmd == "open":
            held = self.holding[arm]
            if held:
                obj = self.objects[held]
                support = kin.TABLE_Z
                for other in self.objects.values():
                    if other.object_id == held or other.held_by is not None:
                        continue
                    if (math.dist(obj.xyz[:2], other.xyz[:2]) < (obj.size + other.size) / 2
                            and other.xyz[2] + other.height / 2 <= obj.xyz[2] + 0.001):
                        support = max(support, other.xyz[2] + other.height / 2)
                obj.xyz = np.array([obj.xyz[0], obj.xyz[1], support + obj.height / 2])
                obj.held_by = None
                self.holding[arm] = None
            self.gripper[arm] = float(d.get("opening", OPENING))
        else:
            return {"error": f"cmd must be open|close, got {cmd!r}"}
        held = self.holding[arm]
        width = self.objects[held].size if held else 0.0
        self.steps += 1
        return {"opening": float(self.gripper[arm]), "holding": held, "width_m": width,
                "evidence_tier": "SENSOR_VERIFIED"}

    def _home(self, d: dict):
        arm = d.get("arm")
        arms = kin.ARMS if arm == "both" else (arm,)
        if arm != "both" and arm not in kin.ARMS:
            return {"error": f"arm must be left|right|both, got {arm!r}"}
        for name in arms:
            self.q[name] = np.asarray(HOME_Q, dtype=float)
            if self.holding[name]:
                self.objects[self.holding[name]].xyz = self._tcp(name).copy()
        self.steps += 25
        return {"ok": True, "final_dist_m": 0.0, "steps_used": 25,
                "evidence_tier": "EXACT_KINEMATIC"}

    def _locate(self, d: dict):
        text = str(d.get("text", "")).lower()
        matches = []
        for obj in self.objects.values():
            if obj.held_by is not None:
                continue
            if self._matches(obj, text):
                matches.append(obj)
        if not matches:
            return {"found": False, "ambiguous": False, "candidates": [],
                    "evidence_tier": "VISUAL_ESTIMATE"}
        matches.sort(key=lambda o: o.object_id)
        first = matches[0]
        center = first.xyz + np.array([0.0, 0.0, first.height / 2])
        return {"found": True, "ambiguous": len(matches) > 1,
                "candidates": [o.object_id for o in matches],
                "center_xyz": [float(v) for v in center],
                "grasp_yaw": float(first.yaw), "evidence_tier": "VISUAL_ESTIMATE"}

    @staticmethod
    def _matches(obj: SceneObject, text: str) -> bool:
        if obj.object_id.lower() == text:
            return True
        if obj.digit is not None and text in {str(obj.digit), f"digit {obj.digit}", f"number {obj.digit}"}:
            return True
        words = text.split()
        if obj.color in words and (obj.kind in words or "block" in words or obj.digit is not None):
            return True
        if text in {"block", "blocks", "object", "objects"} and obj.kind == "block":
            return True
        return False

    def _back_project(self, d: dict):
        row, col = int(d.get("row", -1)), int(d.get("col", -1))
        width, height = (640, 480)
        if not (0 <= row < height and 0 <= col < width):
            return {"valid": False, "evidence_tier": "SENSOR_VERIFIED"}
        xy = self._pixel_to_xy(row, col, width, height)
        best, best_dist = None, 0.05
        for obj in self.objects.values():
            dist = math.dist(xy, obj.xyz[:2])
            if dist < best_dist:
                best, best_dist = obj, dist
        if best is None:
            return {"valid": True, "world_xyz": [xy[0], xy[1], kin.TABLE_Z],
                    "evidence_tier": "SENSOR_VERIFIED"}
        return {"valid": True, "world_xyz": [float(v) for v in best.xyz],
                "evidence_tier": "SENSOR_VERIFIED"}

    # -- authoritative judge ------------------------------------------------

    def _judge(self) -> dict:
        placements = []
        for object_id, target in self.targets.items():
            obj = self.objects[object_id]
            deviation = float(np.linalg.norm(obj.xyz - np.asarray(target.xyz)))
            placements.append({"object_id": object_id, "deviation_m": deviation,
                               "closed": obj.held_by is None and deviation <= TARGET_TOL})
        displaced = [
            obj.object_id for obj in self.objects.values()
            if not obj.is_target and float(np.linalg.norm(obj.xyz - self.initial_xyz[obj.object_id])) > NON_TARGET_TOL
        ]
        homed = self._arms_homed()
        grippers_open = all(self.gripper[arm] > 0.8 for arm in kin.ARMS)
        solved = (all(p["closed"] for p in placements) and not displaced
                  and homed and grippers_open)
        return {"placements": placements, "non_target_displaced": displaced,
                "arms_homed": homed, "grippers_open": grippers_open, "solved": solved}

    def verify_physical(self) -> dict:
        """Physical facts for the MCP embodied_verify_scene obligation mapper."""
        return self._judge()

    # -- rendering --------------------------------------------------------------

    @staticmethod
    def _dims(resolution: str):
        return (640, 480) if resolution == "high" else (320, 240)

    @staticmethod
    def _xy_to_pixel(xy, width, height, *, center=(0.0, -0.05), span=(1.5, 1.2)):
        col = int((xy[0] - center[0]) / span[0] * width + width / 2)
        row = int(height / 2 - (xy[1] - center[1]) / span[1] * height)
        return row, col

    @staticmethod
    def _pixel_to_xy(row, col, width, height, *, center=(0.0, -0.05), span=(1.5, 1.2)):
        x = (col - width / 2) / width * span[0] + center[0]
        y = (height / 2 - row) / height * span[1] + center[1]
        return (x, y)

    def _render_png(self, camera: str, resolution: str) -> bytes:
        from PIL import Image, ImageDraw

        width, height = self._dims(resolution)
        wrist = camera.startswith("cam_") and camera.endswith("_wrist")
        arm = "left" if camera == "cam_left_wrist" else "right"
        if wrist:
            center = tuple(self._tcp(arm)[:2])
            span = (0.36, 0.27)
        else:
            center, span = (0.0, -0.05), (1.5, 1.2)
        image = Image.new("RGB", (width, height), (38, 42, 48))
        draw = ImageDraw.Draw(image)
        for obj in self.objects.values():
            row, col = self._xy_to_pixel(obj.xyz[:2], width, height, center=center, span=span)
            radius = max(3, int(obj.size / span[0] * width / 2))
            color = COLORS.get(obj.color, (200, 200, 200))
            draw.ellipse((col - radius, row - radius, col + radius, row + radius), fill=color)
            if obj.digit is not None:
                draw.text((col - 4, row - 6), str(obj.digit), fill=(255, 255, 255))
        for name in kin.ARMS:
            row, col = self._xy_to_pixel(self._tcp(name)[:2], width, height, center=center, span=span)
            draw.line((col - 8, row, col + 8, row), fill=(255, 255, 255), width=2)
            draw.line((col, row - 8, col, row + 8), fill=(255, 255, 255), width=2)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def _render_world_map(self, resolution: str) -> bytes:
        width, height = self._dims(resolution)
        world = np.zeros((height, width, 3), dtype=np.float32)
        world[:, :, 2] = kin.TABLE_Z
        for row in range(height):
            for col in range(width):
                x, y = self._pixel_to_xy(row, col, width, height)
                world[row, col, 0] = x
                world[row, col, 1] = y
        for obj in self.objects.values():
            row, col = self._xy_to_pixel(obj.xyz[:2], width, height)
            radius = max(2, int(obj.size / 1.5 * width / 2))
            r0, r1 = max(0, row - radius), min(height, row + radius)
            c0, c1 = max(0, col - radius), min(width, col + radius)
            world[r0:r1, c0:c1, 2] = obj.xyz[2] + obj.height / 2
        buffer = io.BytesIO()
        np.savez_compressed(buffer, array=world)
        return buffer.getvalue()
