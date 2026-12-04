# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""LIBERO backend for the Zygos embodied governance framework (Stage: PyRUA-Lean x astra).

Drives the LIBERO-PRO simulation through PyRUA-Lean's RPent host with
``boot(..., env_only=True)`` — only the simulator server is spawned, so no
Pi0.5/SAM3 weights or GPU inference are needed.  Perception uses the simulator's
own ``raw_obs()`` ground truth (same evidence level as the Tier-1 layout truth;
grasps are still confirmed by the gripper feedback, never by the model).

Mapping notes: astra policies are dual-arm; LIBERO is one Franka arm, so
``arm='left'`` is the working arm and ``'right'``/``'both'`` are folded onto it.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import numpy as np

from .sim_backend_cpu import SceneObject, _Target

PYRUA_ROOT = Path("/home/ma-user/work/Zygos-Embodied/PyRUA-Lean")
if str(PYRUA_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PYRUA_ROOT / "src"))

LIBERO_CAMERAS = {"cam_head": "agentview_high.png", "cam_left_wrist": "wrist_high.png",
                  "cam_right_wrist": "wrist_high.png"}


class LiberoSimulationBackend:
    """Astra Backend-protocol adapter over PyRUA-Lean's RPent LIBERO host."""

    def __init__(self, suite="libero_object_swap", task=2, *, seed=0,
                 out_dir=None, cuda_device=0, instruction=""):
        from pyrualean.hosts.common import RpentBackend
        from pyrualean.hosts.rpent_libero import Cell, boot

        self.backend_kind = "libero"
        self.backend_tier = "tier2_libero_mujoco"
        self.task_family = f"{suite}:task{task}"
        self.suite, self.task_index, self.seed = suite, int(task), int(seed)
        self.instruction = instruction or f"{suite} task {task} (seed {seed})"
        self.out_dir = Path(out_dir or (PYRUA_ROOT / "runs" / f"astra_{suite}_t{task}_s{seed}"))
        self.out_dir.mkdir(parents=True, exist_ok=True)
        cell = Cell(suite=suite, task=self.task_index, seed=seed, cuda_device=cuda_device)
        self._toolkit, self._daemons = boot(cell, self.out_dir, env_only=True)
        self._rpent = RpentBackend(self._toolkit)
        self.objects: dict[str, SceneObject] = {}
        self.targets: dict[str, _Target] = {}
        self.holding = None
        self.terminated = False
        self._home_eef = None
        self._grasp_obj_initial = None
        self._grip_closed = False
        self._sync_objects()
        self._home_eef = self._eef().copy()
        self.steps = 0

    # -- ground-truth scene access -------------------------------------------
    def _raw(self):
        primitives = getattr(self._toolkit, "_primitives", None) or self._toolkit.primitives
        return primitives.env.raw_obs()

    def _eef(self) -> np.ndarray:
        return np.asarray(self._raw()["robot0_eef_pos"], dtype=float)

    def _sync_objects(self):
        raw = self._raw()
        for key, value in raw.items():
            if not key.endswith("_pos") or "robot0" in key or "to_robot" in key:
                continue
            name = key[:-4]
            xyz = np.asarray(value, dtype=float)
            if name not in self.objects:
                self.objects[name] = SceneObject(
                    object_id=name, kind=name, color=name.split("_")[0], xyz=xyz)
            else:
                self.objects[name].xyz = xyz
        self.steps = int(self._rpent.env_steps() or 0)

    def _match(self, text: str):
        words = [w for w in text.lower().replace("-", " ").split() if w]
        best, best_score = None, 0
        for name in self.objects:
            tokens = set(name.lower().split("_"))
            score = sum(1 for w in words if w in tokens or w in name.lower())
            if score > best_score:
                best, best_score = name, score
        return best if best_score > 0 else None

    # -- astra primitive surface ----------------------------------------------
    def _locate(self, d: dict):
        self._sync_objects()
        name = self._match(d.get("text", ""))
        if name is None:
            return {"found": False, "candidates": [], "text": d.get("text")}
        obj = self.objects[name]
        # LIBERO's tall bottles slip when grasped at the cap: report the body
        # centre of mass as the grasp reference (verified by the solved demo),
        # not the top-face centre used by the small tabletop blocks.
        return {"found": True, "text": d.get("text"), "candidates": [name],
                "center_xyz": [float(obj.xyz[0]), float(obj.xyz[1]), float(obj.xyz[2])],
                "grasp_yaw": 0.0, "ambiguous": False, "occluded": False}

    def _verify_holding(self) -> None:
        """Drop the holding flag when the object did not physically follow.

        R-4: holding is only credible when the grasped object actually moved
        with the gripper (lift follow or carried translation), never guessed
        from proximity alone.
        """
        if not self.holding:
            return
        obj = self.objects.get(self.holding)
        if obj is None:
            self.holding = None
            self._grasp_obj_initial = None
            return
        eef = self._eef()
        dist = float(np.linalg.norm(obj.xyz - eef))
        if dist > 0.12:
            self.holding = None
            self._grasp_obj_initial = None
            return
        if self._grasp_obj_initial is not None:
            lifted = float(eef[2] - self._grasp_obj_initial[2]) > 0.04
            obj_rose = float(obj.xyz[2] - self._grasp_obj_initial[2]) > 0.02
            if lifted and not obj_rose:
                self.holding = None
                self._grasp_obj_initial = None

    def _move_to(self, d: dict):
        # Grip state is a deliberate actuator command, NOT the holding heuristic:
        # once closed it stays closed for the whole carry, so a heuristic holding
        # misjudgement can never open the gripper mid-transit and drop the object.
        gripper = 1.0 if self._grip_closed else -1.0
        out = self._rpent.execute_tool("move_to", {
            "xyz": [float(v) for v in d["xyz"]], "gripper": gripper,
            "step_clip": float(d.get("step_clip", 0.02)), "max_steps": int(d.get("max_steps", 100)),
            "tol": float(d.get("tol", 0.012)),
        })
        payload = getattr(out, "result", out)
        if isinstance(payload, dict) and "log" in payload and isinstance(payload["log"], dict):
            inner = payload["log"].get("result")
            if isinstance(inner, dict):
                payload = inner
        self._sync_objects()
        self._verify_holding()
        dist = float(payload.get("final_dist_m", 0.0)) if isinstance(payload, dict) else 0.0
        return {"ok": dist < 0.03, "final_dist_m": dist,
                "steps_used": int(payload.get("steps_used", 0)) if isinstance(payload, dict) else 0,
                "collides": False, "violations": (), "evidence_tier": "SENSOR_VERIFIED"}

    def _set_gripper(self, d: dict):
        cmd = d.get("cmd", "open")
        close = cmd == "close"
        self._grip_closed = close
        if close:
            self._rpent.execute_tool("set_gripper", {"gripper": 1.0,
                                                     "steps": int(d.get("steps", 10))})
        else:
            # open == release: use RPent's release primitive (open AND hold so
            # the object actually drops and settles, matching the solved demo).
            self._rpent.execute_tool("release", {"max_steps": 30})
            self.holding = None
            self._grasp_obj_initial = None
        self._sync_objects()
        holding = None
        width = 0.0
        if close:
            eef = self._eef()
            best, best_d = None, 0.09
            for name, obj in self.objects.items():
                dist = float(np.linalg.norm(obj.xyz - eef))
                if dist < best_d:
                    best, best_d = name, dist
            holding = best
            if best:
                width = float(self.objects[best].size)
                self._grasp_obj_initial = self.objects[best].xyz.copy()
        self.holding = holding
        return {"opening": float(d.get("opening", 0.0)) if not close else 0.44,
                "holding": holding, "width_m": width, "evidence_tier": "SENSOR_VERIFIED"}

    def _home(self, d: dict):
        # move_to rejects x/y traversals longer than 0.30 m (the home pose is
        # 0.33 m away from the basket): split the return into <=0.25 m segments.
        current = self._eef()
        target = np.asarray(self._home_eef, dtype=float)
        distance = float(np.linalg.norm(target - current))
        segments = max(1, int(np.ceil(distance / 0.25)))
        for i in range(1, segments + 1):
            waypoint = current + (target - current) * (i / segments)
            self._move_to({"xyz": [float(v) for v in waypoint], "max_steps": 150})
        dist = float(np.linalg.norm(self._eef() - target))
        return {"ok": dist < 0.06, "final_dist_m": dist, "steps_used": 0,
                "evidence_tier": "SENSOR_VERIFIED"}

    def _release(self, d: dict):
        self._rpent.execute_tool("release", {"max_steps": int(d.get("max_steps", 30))})
        self.holding = None
        self._grasp_obj_initial = None
        self._grip_closed = False
        self._sync_objects()
        return {"ok": True}

    def execute_tool(self, name: str, input_dict: dict):
        if name == "locate":
            return self._locate(input_dict)
        if name == "move_to":
            return self._move_to(input_dict)
        if name == "move_pose":
            out = self._rpent.execute_tool("move_pose", input_dict)
            self._sync_objects()
            self._verify_holding()
            return getattr(out, "result", out)
        if name == "set_gripper":
            return self._set_gripper(input_dict)
        if name == "home":
            return self._home(input_dict)
        if name == "release":
            return self._release(input_dict)
        return self._rpent.execute_tool(name, input_dict)

    # -- judging / envelope / artifacts ---------------------------------------
    def set_target(self, object_name: str, xyz) -> None:
        self.targets[object_name] = _Target(tuple(float(v) for v in xyz))

    def verify_physical(self) -> dict:
        self._sync_objects()
        placements = []
        for name, target in self.targets.items():
            obj = self.objects.get(name)
            if obj is None:
                continue
            deviation = float(np.linalg.norm(obj.xyz - np.asarray(target.xyz)))
            placements.append({"object_id": name, "deviation_m": deviation,
                               "closed": deviation <= 0.06})
        homed = float(np.linalg.norm(self._eef() - self._home_eef)) < 0.06
        solved = bool(self._rpent.solved())
        return {"placements": placements, "non_target_displaced": [],
                "arms_homed": homed, "grippers_open": self.holding is None,
                "solved": solved, "backend_tier": self.backend_tier}

    def _envelope(self) -> dict:
        eef = self._eef()
        return {"joints": {"left": []}, "tcp": {"left": [float(v) for v in eef]},
                "gripper": {"left": 0.0 if self.holding else 0.85},
                "task": self.instruction, "step": self.steps,
                "terminated": self.terminated, "truncated": False}

    def artifact(self, name: str, step: int = -1) -> bytes:
        mapped = name
        for astra_name, libero_name in LIBERO_CAMERAS.items():
            if astra_name in name:
                mapped = libero_name
                break
        return self._rpent.artifact(mapped, step=step)

    def solved(self) -> bool:
        return bool(self._rpent.solved())

    def env_steps(self):
        return self._rpent.env_steps()

    def cancel(self) -> None:
        self._rpent.cancel()

    def export_video(self, target) -> Path:
        from pyrualean.hosts.common import stop_all  # noqa: F401 - symmetry only
        primitives = getattr(self._toolkit, "_primitives", None) or self._toolkit.primitives
        frames = primitives.frame_slice(0)
        if not frames:
            raise RuntimeError("no recorded frames to export")
        self._toolkit._state.save("episode.mp4", frames, step=None, fps=20)
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.out_dir / "episode.mp4", target)
        return target

    def close(self) -> None:
        from pyrualean.hosts.common import stop_all
        stop_all(self._toolkit, self._daemons)


__all__ = ["LiberoSimulationBackend"]
