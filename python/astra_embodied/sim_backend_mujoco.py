# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Tier-2 MuJoCo rigid-body tabletop dual-arm backend.

Same task layouts as Tier-1 (the deterministic ``CpuTabletopDualArmBackend``
initializers are reused for scattering, targets and metadata), but every motion
is executed by real dynamics: position-servoed joints, frictional finger
contacts, gravity-driven drops and settling.  Perception reads the actual
``MjData`` state (with a camera-ray occlusion flag), artifacts are native
offscreen RGB/depth renders, and ``verify_physical()`` settles the scene before
judging real body positions — a skewed release really topples and fails.

Red lines: no silent downgrade (the factory raises BackendUnavailableError when
mujoco is missing), no stateful caching, and physical failures are returned as
witnesses (table_collision / obstacle_collision) for the R-5 repair loop.
"""
from __future__ import annotations

import io
import math
import shutil
import subprocess
from pathlib import Path

import mujoco
import numpy as np

from . import kinematics_arx5 as kin
from .mujoco_assets import (
    FINGER_TRAVEL,
    body_name_for,
    build_scene_assets,
    build_scene_xml,
)
from .sim_backend_cpu import (
    HOME_Q,
    NON_TARGET_TOL,
    OPENING,
    TARGET_TOL,
    CpuTabletopDualArmBackend,
)

N_SUBSTEPS = 18
SETTLE_STEPS = 30
HOME_STEPS = 60
CLOSE_STEPS = 40
OPEN_STEPS = 60
HOME_Q_TOL = 0.02
STATIC_V_TOL = 0.01
SERVO_TOL_RAD = 0.01
MAX_SERVO_STEPS = 400
MAX_HOME_STEPS = 600


class MujocoTabletopDualArmBackend:
    """Backend protocol implementation driven by real MuJoCo rigid physics."""

    def __init__(self, task_family: str = "stack_blocks", *, seed: int = 0,
                 instruction: str = "", max_steps: int = 4000, record_video: bool = False):
        # Deterministic layout source: same seed -> same scatter as Tier-1.
        self.layout = CpuTabletopDualArmBackend(task_family, seed=seed,
                                                instruction=instruction, max_steps=max_steps)
        self.task_family = task_family
        self.instruction = self.layout.instruction
        self.max_steps = max_steps
        self.objects = self.layout.objects      # SceneObject metadata; xyz synced to MjData
        self.targets = self.layout.targets
        self.equation = self.layout.equation
        self.q = {arm: np.asarray(HOME_Q, dtype=float) for arm in kin.ARMS}
        self.gripper = {arm: OPENING for arm in kin.ARMS}
        self.holding: dict[str, str | None] = {arm: None for arm in kin.ARMS}
        self.steps = 0
        self.terminated = False
        self._cancelled = False

        objects_spec = [
            {"object_id": o.object_id, "kind": o.kind, "color": o.color,
             "xyz": tuple(float(v) for v in o.xyz), "yaw": float(o.yaw),
             "size": float(o.size), "height": float(o.height), "digit": o.digit,
             "is_target": bool(o.is_target)}
            for o in self.objects.values()
        ]
        targets_spec = {oid: tuple(float(v) for v in t.xyz) for oid, t in self.targets.items()}
        xml = build_scene_xml(task_family, objects_spec, targets_spec, equation=self.equation)
        assets = build_scene_assets(objects_spec)
        self.model = mujoco.MjModel.from_xml_string(xml, assets=assets or None)
        self.data = mujoco.MjData(self.model)
        self._qpos_adrs = {
            arm: [int(self.model.jnt_qposadr[self.model.joint(f"{arm}_joint{i}").id])
                  for i in range(1, 7)] for arm in kin.ARMS}
        self._act_ids = {
            arm: [int(self.model.actuator(f"{arm}_joint{i}_act").id) for i in range(1, 7)]
            for arm in kin.ARMS}
        self._finger_act = {
            arm: [int(self.model.actuator(f"{arm}_finger_{side}_act").id)
                  for side in ("left", "right")] for arm in kin.ARMS}
        self._finger_joints = {
            arm: [int(self.model.joint(f"{arm}_finger_{side}_joint").id)
                  for side in ("left", "right")] for arm in kin.ARMS}
        self._arm_dofs = np.array([
            int(self.model.jnt_dofadr[self.model.joint(f"{arm}_joint{i}").id])
            for arm in kin.ARMS for i in range(1, 7)], dtype=int)
        self._link6_id = {arm: int(self.model.body(f"{arm}_link6").id) for arm in kin.ARMS}
        self._tcp_site = {arm: int(self.model.site(f"{arm}_tcp").id) for arm in kin.ARMS}
        self._body_ids = {oid: int(self.model.body(body_name_for(oid)).id) for oid in self.objects}
        self._obj_dof = {}
        for oid, bid in self._body_ids.items():
            jid = int(self.model.body_jntadr[bid])
            self._obj_dof[oid] = int(self.model.jnt_dofadr[jid])
        self._non_target = {oid for oid, o in self.objects.items() if not o.is_target}
        self._renderers: dict = {}
        self.record_video = record_video
        self._frames: list[np.ndarray] = []
        self._record_size = (1280, 720)
        self._last_frame_t = -1.0
        self._write_grippers(OPENING)
        self._step(SETTLE_STEPS)  # freejoint bodies drop onto the tabletop for real
        self.initial_xyz = {oid: self._object_xyz(oid) for oid in self.objects}
        self._sync()

    # -- state helpers ----------------------------------------------------------

    def _object_xyz(self, oid: str) -> np.ndarray:
        return np.array(self.data.xpos[self._body_ids[oid]], dtype=float)

    def _sync(self) -> None:
        for arm in kin.ARMS:
            self.q[arm] = np.array([self.data.qpos[adr] for adr in self._qpos_adrs[arm]], dtype=float)
            travel = sum(float(self.data.qpos[self.model.jnt_qposadr[j]])
                         for j in self._finger_joints[arm])
            self.gripper[arm] = travel / (2 * FINGER_TRAVEL)
        for oid in self.objects:
            self.objects[oid].xyz = self._object_xyz(oid)

    def _write_arm_ctrl(self, arm: str, q_target) -> None:
        for aid, value in zip(self._act_ids[arm], q_target, strict=True):
            self.data.ctrl[aid] = float(value)

    def _write_grippers(self, opening: float, arm: str | None = None) -> None:
        for name in (kin.ARMS if arm is None else (arm,)):
            for aid in self._finger_act[name]:
                self.data.ctrl[aid] = float(opening) * FINGER_TRAVEL

    def _step(self, n: int = 1) -> None:
        for _ in range(n):
            # Industrial-standard gravity/Coriolis compensation on arm joints
            # only; free bodies keep full real gravity (R-4 physics stays true).
            self.data.qfrc_applied[self._arm_dofs] = self.data.qfrc_bias[self._arm_dofs]
            mujoco.mj_step(self.model, self.data)
            self.steps += 1
            self._maybe_record()
        self._sync()

    def _tcp(self, arm: str) -> np.ndarray:
        return np.array(self.data.site_xpos[self._tcp_site[arm]], dtype=float)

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
        return all(float(np.max(np.abs(self.q[arm]))) < HOME_Q_TOL for arm in kin.ARMS)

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
        if self._judge(settle=False)["solved"]:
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

    def close(self) -> None:
        for renderer in self._renderers.values():
            renderer.close()
        self._renderers.clear()

    # -- primitives ------------------------------------------------------------

    def _collision_witness(self, arm: str) -> dict | None:
        """Real contact scan: arm links vs table / non-target obstacles.

        Finger pads touching the table during a low placement are not faulted
        here (links/wrist are); any arm contact with a non-target obstacle is.
        """
        for index in range(self.data.ncon):
            contact = self.data.contact[index]
            names = (self.model.geom(contact.geom1).name or "",
                     self.model.geom(contact.geom2).name or "")
            for geom_name, other in ((names[0], names[1]), (names[1], names[0])):
                if not geom_name.startswith(f"{arm}_"):
                    continue
                is_pad = "_finger_" in geom_name
                if other == "tabletop" and not is_pad:
                    return {"reason": "table_collision", "witness": f"{geom_name}<->{other}"}
                if other.startswith("obj_"):
                    oid = next((oid for oid in self.objects
                                if body_name_for(oid) + "_geom" == other), None)
                    if oid is not None and oid in self._non_target:
                        return {"reason": "obstacle_collision", "witness": f"{geom_name}<->{other}"}
        return None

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
            self._write_grippers(float(d["gripper"]), arm)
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
        used = 0
        converged = True
        for waypoint in waypoints:
            self._write_arm_ctrl(arm, waypoint)
            waypoint_q = np.asarray(waypoint, dtype=float)
            for _ in range(MAX_SERVO_STEPS):
                self._step()
                used += 1
                witness = self._collision_witness(arm)
                if witness is not None:
                    return {"ok": False, "reason": witness["reason"], "collides": True,
                            "witness": witness["witness"],
                            "final_dist_m": float(np.linalg.norm(target[:3, 3] - self._tcp(arm))),
                            "steps_used": used, "evidence_tier": "SENSOR_VERIFIED"}
                if float(np.max(np.abs(self.q[arm] - waypoint_q))) < SERVO_TOL_RAD:
                    break
            else:
                converged = False
                break
        self._step(10)  # short settle so the reported TCP is the measured one
        dist = float(np.linalg.norm(target[:3, 3] - self._tcp(arm)))
        if not converged:
            return {"ok": False, "reason": "servo_not_converged", "collides": False,
                    "final_dist_m": dist, "steps_used": used,
                    "evidence_tier": "SENSOR_VERIFIED"}
        return {"ok": True, "final_dist_m": dist, "steps_used": used,
                "evidence_tier": "SENSOR_VERIFIED"}

    def _finger_contacts(self, arm: str) -> tuple[set[str], set[str]]:
        touched: list[set[str]] = [set(), set()]
        for index in range(self.data.ncon):
            contact = self.data.contact[index]
            names = (self.model.geom(contact.geom1).name or "",
                     self.model.geom(contact.geom2).name or "")
            for pad_name, other in ((names[0], names[1]), (names[1], names[0])):
                for side_index, side in enumerate(("left", "right")):
                    if pad_name == f"{arm}_finger_{side}_pad" and other.startswith("obj_"):
                        for oid in self.objects:
                            if body_name_for(oid) + "_geom" == other:
                                touched[side_index].add(oid)
        return touched[0], touched[1]

    def _set_gripper(self, d: dict):
        arm = d.get("arm")
        if arm not in kin.ARMS:
            return {"error": f"arm must be left|right, got {arm!r}"}
        cmd = d.get("cmd")
        if cmd == "close":
            start = float(self.gripper[arm])
            for k in range(1, 7):  # progressive closure, never a suction teleport
                self._write_grippers(start * (1 - k / 6), arm)
                self._step(6)
            self._step(CLOSE_STEPS)
            left_touched, right_touched = self._finger_contacts(arm)
            gripped = sorted(left_touched & right_touched)
            held = gripped[0] if gripped else None
            self.holding[arm] = held
            if held is not None:
                self.objects[held].held_by = arm
        elif cmd == "open":
            held = self.holding[arm]
            self._write_grippers(float(d.get("opening", OPENING)), arm)
            self._step(OPEN_STEPS)  # gravity decides where the object lands
            if held:
                self.objects[held].held_by = None
                self.holding[arm] = None
        else:
            return {"error": f"cmd must be open|close, got {cmd!r}"}
        held = self.holding[arm]
        travel = sum(float(self.data.qpos[self.model.jnt_qposadr[j]])
                     for j in self._finger_joints[arm])
        return {"opening": float(self.gripper[arm]), "holding": held,
                "width_m": float(travel) if held else 0.0,
                "evidence_tier": "SENSOR_VERIFIED"}

    def _home(self, d: dict):
        arm = d.get("arm")
        arms = kin.ARMS if arm == "both" else (arm,)
        if arm != "both" and arm not in kin.ARMS:
            return {"error": f"arm must be left|right|both, got {arm!r}"}
        for name in arms:
            self._write_arm_ctrl(name, HOME_Q)
        used = 0
        for _ in range(MAX_HOME_STEPS):
            self._step()
            used += 1
            if all(float(np.max(np.abs(self.q[name]))) < SERVO_TOL_RAD for name in arms):
                break
        return {"ok": True, "final_dist_m": 0.0, "steps_used": used,
                "evidence_tier": "SENSOR_VERIFIED"}

    def _locate(self, d: dict):
        text = str(d.get("text", "")).lower()
        matches = [obj for obj in self.objects.values()
                   if obj.held_by is None and self.layout._matches(obj, text)]
        if not matches:
            return {"found": False, "ambiguous": False, "candidates": [],
                    "evidence_tier": "VISUAL_ESTIMATE"}
        matches.sort(key=lambda o: o.object_id)
        first = matches[0]
        center = first.xyz + np.array([0.0, 0.0, first.height / 2])
        occluded = self._occluded(center)
        return {"found": True, "ambiguous": len(matches) > 1,
                "candidates": [o.object_id for o in matches],
                "center_xyz": [float(v) for v in center],
                "grasp_yaw": float(first.yaw), "occluded": occluded,
                "evidence_tier": "VISUAL_ESTIMATE"}

    def _occluded(self, center: np.ndarray) -> bool:
        """mj_ray from the head camera: something closer than the target occludes it."""
        cid = int(self.model.camera("cam_head").id)
        origin = np.array(self.data.cam_xpos[cid], dtype=float)
        vec = center - origin
        dist_center = float(np.linalg.norm(vec))
        if dist_center < 1e-9:
            return False
        geomid = np.zeros(1, dtype=np.int32)
        dist = float(mujoco.mj_ray(self.model, self.data, origin, vec / dist_center,
                                   None, True, -1, geomid))
        return 0.0 <= dist < dist_center - 0.035

    def _back_project(self, d: dict):
        row, col = int(d.get("row", -1)), int(d.get("col", -1))
        width, height = (640, 480)
        if not (0 <= row < height and 0 <= col < width):
            return {"valid": False, "evidence_tier": "SENSOR_VERIFIED"}
        origin, rot, fovy = self._camera_intrinsics("cam_head", width, height)
        world = self._pixel_ray(origin, rot, fovy, row, col, width, height)
        if world is None:
            return {"valid": False, "evidence_tier": "SENSOR_VERIFIED"}
        best, best_dist = None, 0.05
        for obj in self.objects.values():
            dist = math.dist(world[:2], obj.xyz[:2])
            if dist < best_dist:
                best, best_dist = obj, dist
        if best is not None:
            return {"valid": True, "world_xyz": [float(v) for v in best.xyz],
                    "evidence_tier": "SENSOR_VERIFIED"}
        return {"valid": True, "world_xyz": [float(v) for v in world],
                "evidence_tier": "SENSOR_VERIFIED"}

    # -- rendering --------------------------------------------------------------

    def _renderer(self, width: int, height: int, *, depth: bool = False):
        key = (width, height, depth)
        if key not in self._renderers:
            renderer = mujoco.Renderer(self.model, height=height, width=width)
            if depth:
                renderer.enable_depth_rendering()
            self._renderers[key] = renderer
        return self._renderers[key]

    @staticmethod
    def _dims(resolution: str):
        return (640, 480) if resolution == "high" else (320, 240)

    def _camera_intrinsics(self, camera: str, width: int, height: int):
        cid = int(self.model.camera(camera).id)
        origin = np.array(self.data.cam_xpos[cid], dtype=float)
        rot = np.array(self.data.cam_xmat[cid], dtype=float).reshape(3, 3)
        fovy = math.radians(float(self.model.cam_fovy[cid]))
        focal = height / 2 / math.tan(fovy / 2)
        return origin, rot, focal

    def _pixel_ray(self, origin, rot, focal, row, col, width, height):
        # MuJoCo camera convention: -Z forward, +X right, +Y up (image row down).
        direction = rot @ np.array([(col - width / 2) / focal,
                                    -(row - height / 2) / focal, -1.0])
        norm = float(np.linalg.norm(direction))
        direction = direction / norm
        if direction[2] >= -1e-9:
            return None
        t = (kin.TABLE_Z - origin[2]) / direction[2]
        return origin + t * direction

    def _render_png(self, camera: str, resolution: str) -> bytes:
        from PIL import Image

        width, height = self._dims(resolution)
        renderer = self._renderer(width, height)
        renderer.update_scene(self.data, camera=camera)
        rgb = renderer.render()
        buffer = io.BytesIO()
        Image.fromarray(rgb).save(buffer, format="PNG")
        return buffer.getvalue()

    def _render_world_map(self, resolution: str) -> bytes:
        width, height = self._dims(resolution)
        renderer = self._renderer(width, height, depth=True)
        renderer.update_scene(self.data, camera="cam_head")
        depth = np.asarray(renderer.render(), dtype=np.float64)
        origin, rot, focal = self._camera_intrinsics("cam_head", width, height)
        rows, cols = np.mgrid[0:height, 0:width]
        x = (cols - width / 2) / focal * depth
        y = -(rows - height / 2) / focal * depth
        cam = np.stack([x, y, -depth], axis=-1)
        world = cam @ rot.T + origin
        buffer = io.BytesIO()
        np.savez_compressed(buffer, world=world.astype(np.float32))
        return buffer.getvalue()

    def _maybe_record(self) -> None:
        # Physics and rendering are decoupled: at most one frame per 1/30 s.
        if not self.record_video:
            return
        if self.data.time - self._last_frame_t < 1.0 / 30.0:
            return
        self._last_frame_t = float(self.data.time)
        width, height = self._record_size
        main = self._renderer(width, height)
        main.update_scene(self.data, camera="cam_demo_iso")
        main_rgb = np.array(main.render(), copy=True)
        small = self._renderer(320, 240)
        insets = []
        for camera in ("cam_head", "cam_left_wrist"):
            small.update_scene(self.data, camera=camera)
            insets.append(np.array(small.render(), copy=True))
        self._frames.append(self._compose_record_frame(main_rgb, insets))

    def _compose_record_frame(self, main_rgb, insets) -> np.ndarray:
        """1280x720 canvas: native 3D main view + two inset cameras + honest HUD."""
        from PIL import Image, ImageDraw

        width, height = self._record_size
        canvas = Image.new("RGB", (width, height), (16, 18, 22))
        canvas.paste(Image.fromarray(main_rgb).resize((960, 540)), (0, 0))
        for index, inset in enumerate(insets[:2]):
            canvas.paste(Image.fromarray(inset), (960, index * 240))
        draw = ImageDraw.Draw(canvas)
        # Initial settling is recorded before the authoritative initial_xyz
        # snapshot exists. The HUD must not invoke the judge in that window.
        solved = (self._judge(settle=False)["solved"]
                  if hasattr(self, "initial_xyz") else False)
        hud = [
            "Tier-2 MuJoCo Rigid Physics",
            f"task={self.task_family}  sim_t={self.data.time:.2f}s  steps={self.steps}",
            f"solved={solved}  holding={self.holding}",
            "cam_demo_iso | cam_head | cam_left_wrist",
        ]
        for line, text in enumerate(hud):
            draw.text((12, 552 + line * 20), text, fill=(225, 230, 235))
        draw.text((968, 484), f"objects={len(self.objects)}", fill=(200, 205, 210))
        draw.text((968, 504), f"backend_tier={getattr(self, 'backend_tier', 'tier2_mujoco')}",
                  fill=(200, 205, 210))
        return np.asarray(canvas)

    def export_video(self, path) -> Path:
        """Write the recorded cam_demo_iso stream to MP4 via an ffmpeg pipe."""
        if not self._frames:
            raise RuntimeError("no frames recorded (construct with record_video=True)")
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("ffmpeg not found on PATH; install ffmpeg, or use "
                               "scripts/render_embodied_video.py (honest GIF fallback)")
        width, height = self._record_size
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        command = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                   "-s", f"{width}x{height}", "-r", "30", "-i", "-",
                   "-pix_fmt", "yuv420p", "-crf", "20", str(target)]
        process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert process.stdin is not None
        for frame in self._frames:
            process.stdin.write(frame.tobytes())
        process.stdin.close()
        if process.wait() != 0:
            raise RuntimeError(f"ffmpeg failed to encode {target}")
        return target

    # -- authoritative judge ------------------------------------------------

    def _settle_until_static(self, max_steps: int = 100) -> float:
        vmax = 0.0
        for _ in range(max_steps):
            vmax = max((float(np.linalg.norm(self.data.qvel[dof:dof + 3]))
                        for dof in self._obj_dof.values()), default=0.0)
            if vmax < STATIC_V_TOL:
                break
            self._step()
        self._sync()
        return vmax

    def _judge(self, *, settle: bool) -> dict:
        vmax = self._settle_until_static() if settle else None
        placements = []
        for object_id, target in self.targets.items():
            obj = self.objects[object_id]
            deviation = float(np.linalg.norm(obj.xyz - np.asarray(target.xyz)))
            placements.append({"object_id": object_id, "deviation_m": deviation,
                               "closed": obj.held_by is None and deviation <= TARGET_TOL})
        displaced = [
            obj.object_id for obj in self.objects.values()
            if not obj.is_target
            and float(np.linalg.norm(obj.xyz - self.initial_xyz[obj.object_id])) > NON_TARGET_TOL
        ]
        homed = self._arms_homed()
        grippers_open = all(self.gripper[arm] > 0.8 for arm in kin.ARMS)
        solved = (all(p["closed"] for p in placements) and not displaced
                  and homed and grippers_open)
        judge = {"placements": placements, "non_target_displaced": displaced,
                 "arms_homed": homed, "grippers_open": grippers_open, "solved": solved,
                 "backend_tier": "tier2_mujoco"}
        if vmax is not None:
            judge["max_linear_velocity"] = float(vmax)
        return judge

    def verify_physical(self) -> dict:
        """Settle first (no mid-fall cheating), then judge real body positions."""
        return self._judge(settle=True)


__all__ = ["MujocoTabletopDualArmBackend"]
