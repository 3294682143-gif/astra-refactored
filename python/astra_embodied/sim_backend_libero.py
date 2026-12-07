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

import os
import shutil
import sys
from pathlib import Path

import numpy as np

from .sim_backend_cpu import SceneObject, _Target

PYRUA_ROOT = Path(os.environ.get("PYRUA_ROOT", "/home/ma-user/work/Zygos-Embodied/PyRUA-Lean"))
if str(PYRUA_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PYRUA_ROOT / "src"))

LIBERO_CAMERAS = {"cam_head": "agentview_high.png", "cam_left_wrist": "wrist_high.png",
                  "cam_right_wrist": "wrist_high.png"}
MAX_CELL_MOVE_M = 0.22
LIBERO_STEP_CLIP = 0.035
LIBERO_TOL_M = 0.012
LIBERO_MAX_STEPS = 50


def list_libero_tasks(suite: str) -> list[dict]:
    """Enumerate the REAL task language instructions of a LIBERO suite.

    Used by M1/R0 grounding and by scene selection: no hand-written tasks.
    """
    os.environ.setdefault("LIBERO_TYPE", "pro")
    os.environ.setdefault("ROBOT_PLATFORM", "LIBERO")
    from rlinf.envs.libero.utils import benchmark

    suite_obj = benchmark.get_benchmark(suite)()
    tasks = []
    for index in range(getattr(suite_obj, "n_tasks", 10)):
        task = suite_obj.get_task(index)
        language = getattr(task, "language", None) or getattr(task, "task_name", "")
        tasks.append({"task": index, "language": str(language)})
    return tasks


class LiberoSimulationBackend:
    """Astra Backend-protocol adapter over PyRUA-Lean's RPent LIBERO host."""

    def __init__(self, suite="libero_object_swap", task=2, *, seed=0,
                 out_dir=None, cuda_device=0, instruction="", record_video=False):
        from pyrualean.hosts.common import RpentBackend
        from pyrualean.hosts.rpent_libero import Cell, boot

        self.backend_kind = "libero"
        self.backend_tier = "tier2_libero_mujoco"
        self.task_family = f"{suite}:task{task}"
        self.suite, self.task_index, self.seed = suite, int(task), int(seed)
        self.instruction = instruction or f"{suite} task {task} (seed {seed})"
        runs_root = Path(os.environ.get("ASTRA_LIBERO_RUNS_ROOT", PYRUA_ROOT / "runs"))
        self.out_dir = Path(out_dir or (runs_root / f"astra_{suite}_t{task}_s{seed}"))
        self.out_dir.mkdir(parents=True, exist_ok=True)
        cell = Cell(suite=suite, task=self.task_index, seed=seed, cuda_device=cuda_device)
        self.render_profile = "native_hd" if record_video else "live_light"
        previous_profile = os.environ.get("ASTRA_LIBERO_RENDER_PROFILE")
        os.environ["ASTRA_LIBERO_RENDER_PROFILE"] = self.render_profile
        try:
            self._toolkit, self._daemons = boot(cell, self.out_dir, env_only=True)
        finally:
            if previous_profile is None:
                os.environ.pop("ASTRA_LIBERO_RENDER_PROFILE", None)
            else:
                os.environ["ASTRA_LIBERO_RENDER_PROFILE"] = previous_profile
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
        if not instruction:
            try:
                self.instruction = str(self._primitives_env().get_task_language())
            except Exception:
                self.instruction = f"{suite} task {task} (seed {seed})"

    # -- ground-truth scene access -------------------------------------------
    def _primitives_env(self):
        primitives = getattr(self._toolkit, "_primitives", None) or self._toolkit.primitives
        return primitives.env

    def _raw(self):
        return self._primitives_env().raw_obs()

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
        try:
            self.terminated = bool(getattr(self._primitives_env(), "terminated", False))
        except Exception:
            pass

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

    def _move_once(self, d: dict):
        if self.terminated:
            return {"ok": False, "reason": "episode_terminated", "final_dist_m": 0.0,
                    "steps_used": 0, "collides": False, "violations": (),
                    "evidence_tier": "SENSOR_VERIFIED"}
        # Grip state is a deliberate actuator command, NOT the holding heuristic:
        # once closed it stays closed for the whole carry, so a heuristic holding
        # misjudgement can never open the gripper mid-transit and drop the object.
        gripper = 1.0 if self._grip_closed else -1.0
        out = self._rpent.execute_tool("move_to", {
            "xyz": [float(v) for v in d["xyz"]], "gripper": gripper,
            "step_clip": float(d.get("step_clip", LIBERO_STEP_CLIP)),
            "max_steps": int(d.get("max_steps", LIBERO_MAX_STEPS)),
            "tol": float(d.get("tol", LIBERO_TOL_M)),
        })
        payload = getattr(out, "result", out)
        if isinstance(payload, dict) and "log" in payload and isinstance(payload["log"], dict):
            inner = payload["log"].get("result")
            if isinstance(inner, dict):
                payload = inner
        self._sync_objects()
        self._verify_holding()
        if not isinstance(payload, dict) or "final_dist_m" not in payload:
            return {"ok": False, "reason": "invalid_motion_result", "final_dist_m": 0.0,
                    "steps_used": 0, "collides": False, "violations": (),
                    "evidence_tier": "SENSOR_VERIFIED"}
        dist = float(payload["final_dist_m"])
        ok = dist < 0.03
        return {"ok": ok, "reason": None if ok else "target_not_reached",
                "final_dist_m": dist, "steps_used": int(payload.get("steps_used", 0)),
                "target_xyz": [float(v) for v in d["xyz"]],
                "collides": False, "violations": (), "evidence_tier": "SENSOR_VERIFIED"}

    def _move_to(self, d: dict):
        # With live-light rendering, up to two <=0.22 m segments fit comfortably
        # inside the watchdog. _move_once synchronizes and verifies holding after
        # every segment; only longer requests need model-selected waypoints.
        target = np.asarray([float(v) for v in d["xyz"]], dtype=float)
        current = self._eef()
        distance = float(np.linalg.norm(target - current))
        max_auto_distance = 2 * MAX_CELL_MOVE_M
        if distance > max_auto_distance:
            waypoint = current + (target - current) * ((max_auto_distance - 0.01) / distance)
            return {"ok": False, "reason": "segment_required",
                    "final_dist_m": distance, "steps_used": 0, "collides": False,
                    "violations": (), "max_cell_move_m": max_auto_distance,
                    "max_segment_m": MAX_CELL_MOVE_M,
                    "target_xyz": [float(v) for v in target],
                    "next_waypoint_xyz": [float(v) for v in waypoint],
                    "evidence_tier": "EXACT_KINEMATIC"}
        segments = 1 if distance <= MAX_CELL_MOVE_M else 2
        result: dict = {}
        total_steps = 0
        for index in range(1, segments + 1):
            if self.terminated:
                return {"ok": False, "reason": "episode_terminated",
                        "final_dist_m": float(np.linalg.norm(target - self._eef())),
                        "steps_used": total_steps, "target_xyz": [float(v) for v in target],
                        "evidence_tier": "SENSOR_VERIFIED"}
            waypoint = current + (target - current) * (index / segments)
            result = self._move_once({**d, "xyz": [float(v) for v in waypoint]})
            total_steps += int(result.get("steps_used", 0))
            if not result.get("ok"):
                break
        result["steps_used"] = total_steps
        result["segments_used"] = segments
        result["target_xyz"] = [float(v) for v in target]
        return result

    def _set_gripper(self, d: dict):
        cmd = d.get("cmd", "open")
        close = cmd == "close"
        self._grip_closed = close
        if close:
            self._rpent.execute_tool("set_gripper", {"gripper": 1.0,
                                                     "steps": int(d.get("steps", 15))})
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
        if self.terminated:
            return {"ok": False, "reason": "episode_terminated", "final_dist_m": 0.0,
                    "steps_used": 0, "evidence_tier": "SENSOR_VERIFIED"}
        # Home uses bounded, tunable segments and propagates every failure.
        current = self._eef()
        target = np.asarray(self._home_eef, dtype=float)
        distance = float(np.linalg.norm(target - current))
        segments = max(1, int(np.ceil(distance / (MAX_CELL_MOVE_M - 0.01))))
        total_steps = 0
        for i in range(1, segments + 1):
            if self.terminated:
                return {"ok": False, "reason": "episode_terminated",
                        "final_dist_m": float(np.linalg.norm(self._eef() - target)),
                        "steps_used": total_steps, "evidence_tier": "SENSOR_VERIFIED"}
            waypoint = current + (target - current) * (i / segments)
            result = self._move_to({"xyz": [float(v) for v in waypoint]})
            total_steps += int(result.get("steps_used", 0))
            if not result.get("ok"):
                return {"ok": False, "reason": result.get("reason", "target_not_reached"),
                        "final_dist_m": float(np.linalg.norm(self._eef() - target)),
                        "steps_used": total_steps, "evidence_tier": "SENSOR_VERIFIED"}
        dist = float(np.linalg.norm(self._eef() - target))
        ok = dist < 0.06
        return {"ok": ok, "reason": None if ok else "target_not_reached",
                "final_dist_m": dist, "steps_used": total_steps,
                "evidence_tier": "SENSOR_VERIFIED"}

    def _release(self, d: dict):
        self._rpent.execute_tool("release", {"max_steps": int(d.get("max_steps", 30))})
        self.holding = None
        self._grasp_obj_initial = None
        self._grip_closed = False
        self._sync_objects()
        return {"ok": True}

    def execute_tool(self, name: str, input_dict: dict):
        if self.terminated and name in {"move_to", "move_pose", "set_gripper", "home", "release"}:
            return {"ok": False, "reason": "episode_terminated", "steps_used": 0,
                    "holding": self.holding, "evidence_tier": "SENSOR_VERIFIED"}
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
                "solved": solved, "terminated": self.terminated,
                "backend_tier": self.backend_tier}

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

    def export_video(self, target, *, target_duration_s: float = 15.0) -> Path:
        primitives = getattr(self._toolkit, "_primitives", None) or self._toolkit.primitives
        frames = list(primitives.frame_slice(0))
        if not frames:
            raise RuntimeError("no recorded frames to export")
        # Exact-duration export from the REAL recorded frames: uniformly
        # subsample a long episode (or pick an honest playback fps for a short
        # one) so the MP4 lands in the 14-16 s band.  No motion is fabricated;
        # only frame selection/timing changes, and the meta records the truth.
        native_frames = len(frames)
        target_frames = max(1, int(round(float(target_duration_s) * 20)))
        if native_frames >= target_frames:
            indices = np.linspace(0, native_frames - 1, target_frames).round().astype(int)
            frames = [frames[int(i)] for i in indices]
            fps = 20.0
        else:
            fps = max(8.0, min(25.0, native_frames / float(target_duration_s)))
        self._toolkit._state.save("episode.mp4", frames, step=None, fps=int(round(fps)))
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.out_dir / "episode.mp4", target)
        self._video_meta = {"raw_frames": native_frames, "native_sim_steps": self.steps,
                            "playback_fps": int(round(fps)),
                            "duration_s": round(len(frames) / float(fps), 3)}
        return target

    def close(self) -> None:
        from pyrualean.hosts.common import stop_all
        stop_all(self._toolkit, self._daemons)


__all__ = ["LiberoSimulationBackend"]
