# Copyright 2026 PyRUA-Lean Contributors.
# Licensed under the Apache License, Version 2.0.
# Adapted from PyRUA-Lean (Apache-2.0), modified for Zygos-Embodied on AgentArts:
# every primitive result carries an evidence_tier (red line R-4); the dual-arm
# primitives and api_reference() self-reflection live beside RobotBase.
"""Robot-independent core + dual-arm primitive set of Zygos-Embodied.

A robot class is the only object a policy sees.  Every public method maps 1:1
onto one backend tool and returns a frozen dataclass that always carries an
``evidence_tier``.  ``show(camera)`` implements the on-demand image policy:
images are returned only when the policy asks for them.
"""
from __future__ import annotations

import functools
import inspect
import io
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

from .backend import (
    Backend,
    EpisodeFinished,
    Ledger,
    ToolError,
    raise_for_error,
    unwrap,
)

PRIMITIVE_SETS = ("full", "no-vla")
NO_VLA_MESSAGE = "{name} is not available in this run (no-VLA primitive set)"


@dataclass(frozen=True)
class ArmState:
    """Proprioceptive snapshot of both arms (SENSOR_VERIFIED)."""

    joints: dict[str, tuple[float, ...]]
    tcp: dict[str, tuple[float, float, float]]
    gripper: dict[str, float]
    task: str = ""
    terminated: bool = False
    truncated: bool = False
    step: int = 0
    evidence_tier: str = "SENSOR_VERIFIED"


@dataclass(frozen=True)
class MotionResult:
    arm: str
    ok: bool
    final_dist_m: float
    steps_used: int
    collides: bool = False
    violations: tuple[str, ...] = ()
    evidence_tier: str = "EXACT_KINEMATIC"


@dataclass(frozen=True)
class GripperResult:
    arm: str
    opening: float
    holding: str | None = None
    width_m: float = 0.0
    evidence_tier: str = "SENSOR_VERIFIED"


@dataclass(frozen=True)
class LocateResult:
    found: bool
    text: str
    center_xyz: tuple[float, float, float] | None = None
    grasp_yaw: float = 0.0
    ambiguous: bool = False
    candidates: tuple[str, ...] = ()
    evidence_tier: str = "VISUAL_ESTIMATE"


@dataclass(frozen=True)
class BackProjectResult:
    world_xyz: tuple[float, float, float]
    valid: bool = True
    evidence_tier: str = "SENSOR_VERIFIED"


def api_reference(robot_cls: type, *, primitives: str = "full") -> str:
    """Render the model-facing API reference from signatures and docstrings.

    The prompt can never drift from the code: only public methods (no leading
    underscore) are listed, and the no-vla primitive set hides VLA primitives.
    """
    if primitives not in PRIMITIVE_SETS:
        raise ValueError(f"primitives must be one of {PRIMITIVE_SETS}")
    hidden = set(robot_cls.VLA_PRIMITIVES) if primitives == "no-vla" else set()
    lines = [f"# robo API reference ({robot_cls.NAME or robot_cls.__name__})", ""]
    for name in sorted(dir(robot_cls)):
        if name.startswith("_") or name in hidden:
            continue
        member = inspect.getattr_static(robot_cls, name)
        if isinstance(member, property):
            doc = inspect.getdoc(member) or ""
            lines.append(f"robo.{name}  # property: {doc.splitlines()[0] if doc else ''}")
            continue
        if not callable(member):
            continue
        try:
            signature = str(inspect.signature(member)).replace("(self, ", "(").replace("(self)", "()")
        except (TypeError, ValueError):
            signature = "(...)"
        doc = (inspect.getdoc(member) or "").strip()
        lines.append(f"robo.{name}{signature}")
        if doc:
            lines.extend(f"    {line}" for line in doc.splitlines())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


class RobotBase:
    """Shared machinery of every robot class (see the module docstring)."""

    NAME: ClassVar[str] = ""
    VLA_PRIMITIVES: ClassVar[tuple[str, ...]] = ()
    CAMERAS: ClassVar[tuple[str, ...]] = ("cam_head", "cam_left_wrist", "cam_right_wrist")
    IMAGE_ARTIFACTS: ClassVar[dict[tuple[str, str], str]] = {}
    WORLD_MAP_ARTIFACTS: ClassVar[dict[tuple[str, str], str]] = {}
    SHOW_RESOLUTION: ClassVar[str] = "high"
    STATEFUL_TOOLS: ClassVar[frozenset[str]] = frozenset()
    SUMMARY_KEYS: ClassVar[tuple[str, ...]] = (
        "terminated", "truncated", "success", "final_dist_m", "steps_used",
        "found", "world_xyz", "center_xyz", "step",
    )
    STATE_TOOL: ClassVar[str] = "view_env_state"

    def __init__(self, backend: Backend, *, ledger: Ledger | None = None, primitives: str = "full"):
        if primitives not in PRIMITIVE_SETS:
            raise ValueError(f"primitives must be one of {PRIMITIVE_SETS}, got {primitives!r}")
        self._backend = backend
        self._ledger = ledger if ledger is not None else Ledger()
        self._last_state: Any = None
        self._done = False
        self._truncated = False
        self._stop_reason: str | None = None
        self._show_requests: list[str] = []
        self._primitives = primitives
        self._hidden: frozenset[str] = (
            frozenset(self.VLA_PRIMITIVES) if primitives == "no-vla" else frozenset()
        )
        for name in self._hidden:
            setattr(self, name, functools.partial(self._refuse_hidden, name))

    # -- host-facing helpers -------------------------------------------------

    def _refuse_hidden(self, name: str, *args: Any, **kwargs: Any) -> Any:
        message = NO_VLA_MESSAGE.format(name=name)
        record = self._ledger.open(name, kwargs, stateful=False)
        record.error = f"RuntimeError: {message}"
        raise RuntimeError(message)

    def _take_show_requests(self) -> list[str]:
        requests, self._show_requests = self._show_requests, []
        return requests

    def _reported_success(self) -> bool:
        return self._done or bool(self._backend.solved())

    def _stop_episode(self, reason: str) -> None:
        self._stop_reason = reason
        try:
            self._backend.cancel()
        except Exception:  # noqa: BLE001 - best effort during shutdown
            pass

    def _state_from_envelope(self, envelope: dict[str, Any]) -> Any:
        raise NotImplementedError

    def _summary_dict(self) -> dict[str, Any]:
        raise NotImplementedError

    # -- observation ----------------------------------------------------------

    @property
    def task(self) -> str:
        """The task instruction given by the benchmark (authoritative)."""
        return str(getattr(self._current_state(), "task", ""))

    @property
    def holding(self) -> dict[str, str | None]:
        """Latest backend-verified held object per arm; read-only."""
        return dict(getattr(self._backend, "holding", {}))

    @property
    def done(self) -> bool:
        """True once the environment's success predicate has fired (sticky)."""
        return self._reported_success()

    def state(self, step: int = -1) -> Any:
        """Read the recorded proprioceptive state of step ``step`` (-1 = latest)."""
        payload = self._readonly(self.STATE_TOOL, {"step": int(step)})
        state = self._state_from_envelope(payload)
        if step == -1:
            self._last_state = state
        return state

    def image(self, camera: str, *, resolution: str = "high", step: int = -1) -> Any:
        """Load a recorded camera image as a numpy uint8 array (H, W, 3), RGB."""
        data = self.artifact(self._image_name(camera, resolution), step=step)
        import numpy as np
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            return np.asarray(img.convert("RGB"))

    def world_map(self, camera: str, *, resolution: str = "high", step: int = -1) -> Any:
        """Load per-pixel world coordinates of a recorded image (H, W, 3)."""
        key = (camera, resolution)
        if key not in self.WORLD_MAP_ARTIFACTS:
            raise ValueError(f"no world map for camera={camera!r} resolution={resolution!r}")
        data = self.artifact(self.WORLD_MAP_ARTIFACTS[key], step=step)
        import numpy as np

        loaded = np.load(io.BytesIO(data))
        if isinstance(loaded, np.ndarray):
            return loaded
        with loaded as archive:
            name = "array" if "array" in archive.files else archive.files[0]
            return np.asarray(archive[name])

    def show(self, camera: str) -> None:
        """Attach the current image of ``camera`` to this turn's feedback.

        Costs tokens: look only when a decision depends on it.
        """
        if camera not in self.CAMERAS:
            raise ValueError(f"camera must be one of {self.CAMERAS}")
        if camera not in self._show_requests:
            self._show_requests.append(camera)

    def artifact(self, name: str, *, step: int = -1) -> bytes:
        """Return the raw bytes of a recorded artifact by name (advanced)."""
        record = self._ledger.open("artifact", {"name": name, "step": step}, stateful=False)
        started = time.perf_counter()
        try:
            data = self._backend.artifact(name, step=int(step))
            record.ok = True
            record.summary = {"bytes": len(data)}
            return data
        except BaseException as exc:
            record.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record.elapsed_s = time.perf_counter() - started

    # -- internals ------------------------------------------------------------

    @classmethod
    def _image_name(cls, camera: str, resolution: str) -> str:
        key = (camera, resolution)
        if key not in cls.IMAGE_ARTIFACTS:
            raise ValueError(f"camera must be one of {cls.CAMERAS}")
        return cls.IMAGE_ARTIFACTS[key]

    def _current_state(self) -> Any:
        if self._last_state is None:
            return self.state()
        return self._last_state

    def _guard(self) -> None:
        if self._stop_reason is not None:
            raise EpisodeFinished(self._stop_reason)
        if self._done:
            raise EpisodeFinished("terminated")
        if self._truncated:
            raise EpisodeFinished("truncated")

    def _absorb(self, envelope: dict[str, Any] | None) -> None:
        if envelope is None:
            return
        state = self._state_from_envelope(envelope)
        self._last_state = state
        if envelope.get("terminated") or getattr(state, "terminated", False):
            self._done = True
        if envelope.get("truncated") or getattr(state, "truncated", False):
            self._truncated = True

    def _summary(self, tool: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {key: payload[key] for key in self.SUMMARY_KEYS if key in payload}

    def _readonly(self, tool: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        record = self._ledger.open(tool, kwargs, stateful=False)
        started = time.perf_counter()
        try:
            payload, envelope = unwrap(self._backend.execute_tool(tool, kwargs), tool)
            if envelope is not None:
                self._absorb(envelope)
                payload = envelope
            raise_for_error(tool, payload)
            record.ok = True
            record.summary = self._summary(tool, payload)
            record.evidence_tier = payload.get("evidence_tier")
            return payload
        except BaseException as exc:
            record.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record.elapsed_s = time.perf_counter() - started

    def _stateful(
        self, tool: str, kwargs: dict[str, Any], build: Callable[[dict[str, Any]], Any]
    ) -> Any:
        self._guard()
        record = self._ledger.open(tool, kwargs, stateful=True)
        steps_before = self._backend.env_steps()
        started = time.perf_counter()
        try:
            payload, envelope = unwrap(self._backend.execute_tool(tool, kwargs), tool)
            self._absorb(envelope)
            if payload.get("interrupted") or payload.get("code") == "tool_cancelled":
                raise EpisodeFinished(self._stop_reason or "cancelled")
            if payload.get("outcome") == "OUTCOME_UNKNOWN":
                # Red line R-3: latch and refuse any further stateful dispatch.
                record.outcome = "OUTCOME_UNKNOWN"
                self._stop_episode("timeout")
                raise ToolError(tool, "OUTCOME_UNKNOWN latched; replay forbidden", payload)
            raise_for_error(tool, payload)
            result = build(payload)
            record.ok = True
            record.summary = self._summary(tool, payload)
            record.evidence_tier = getattr(result, "evidence_tier", payload.get("evidence_tier"))
            return result
        except BaseException as exc:
            record.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record.elapsed_s = time.perf_counter() - started
            steps_after = self._backend.env_steps()
            if steps_before is not None and steps_after is not None:
                record.env_steps = max(0, steps_after - steps_before)


class DualArmRobot(RobotBase):
    """Dual ARX-X5 tabletop robot: the policy-facing primitive set."""

    NAME: ClassVar[str] = "zygos_dual_arm"
    STATEFUL_TOOLS: ClassVar[frozenset[str]] = frozenset({"move_to", "set_gripper", "home"})
    SUMMARY_KEYS: ClassVar[tuple[str, ...]] = RobotBase.SUMMARY_KEYS + (
        "holding", "width_m", "opening", "collides", "ok", "reachable", "reason",
        "target_xyz", "next_waypoint_xyz",
    )
    CAMERAS: ClassVar[tuple[str, ...]] = ("cam_head", "cam_left_wrist", "cam_right_wrist")
    IMAGE_ARTIFACTS: ClassVar[dict[tuple[str, str], str]] = {
        (camera, resolution): f"rgb_{camera}_{resolution}.png"
        for camera in CAMERAS
        for resolution in ("high", "low")
    }
    WORLD_MAP_ARTIFACTS: ClassVar[dict[tuple[str, str], str]] = {
        ("cam_head", resolution): f"world_cam_head_{resolution}.npz"
        for resolution in ("high", "low")
    }

    def _state_from_envelope(self, envelope: dict[str, Any]) -> ArmState:
        return ArmState(
            joints={
                arm: tuple(float(v) for v in envelope.get("joints", {}).get(arm, ()))
                for arm in ("left", "right")
            },
            tcp={
                arm: tuple(float(v) for v in envelope.get("tcp", {}).get(arm, (0.0, 0.0, 0.0)))
                for arm in ("left", "right")
            },
            gripper={arm: float(envelope.get("gripper", {}).get(arm, 0.0)) for arm in ("left", "right")},
            task=str(envelope.get("task", "")),
            terminated=bool(envelope.get("terminated", False)),
            truncated=bool(envelope.get("truncated", False)),
            step=int(envelope.get("step", 0)),
        )

    def _summary_dict(self) -> dict[str, Any]:
        state = self._current_state()
        return {"step": state.step, "gripper": dict(state.gripper), "done": self._reported_success()}

    def move_to(
        self,
        xyz,
        *,
        arm: str,
        pitch: float = 90.0,
        yaw: float = 0.0,
        roll: float = 0.0,
        gripper: float | None = None,
        path: str = "line",
    ) -> MotionResult:
        """Move one arm's grasp point to xyz (metres, world frame).

        pitch: pointing angle below horizontal (90 = straight down); yaw:
        heading on the table; roll: finger turn about the pointing axis.
        path="line" follows a straight, collision-checked Cartesian line.
        Returns EXACT_KINEMATIC evidence: final_dist_m is measured by FK.
        """
        kwargs = {
            "xyz": [float(v) for v in xyz], "arm": arm, "pitch": float(pitch),
            "yaw": float(yaw), "roll": float(roll), "path": path,
        }
        if gripper is not None:
            kwargs["gripper"] = float(gripper)
        return self._stateful("move_to", kwargs, lambda p: MotionResult(
            arm=arm, ok=bool(p.get("ok", False)),
            final_dist_m=float(p.get("final_dist_m", 0.0)),
            steps_used=int(p.get("steps_used", 0)),
            collides=bool(p.get("collides", False)),
            violations=tuple(p.get("violations", ())),
        ))

    def set_gripper(self, arm: str, cmd: str, opening: float | None = None) -> GripperResult:
        """Open/close the gripper (cmd="open"|"close", or set opening 0..1).

        After closing, `holding` names the grasped object (or None) and
        width_m is the measured object width between the finger pads.
        """
        kwargs: dict[str, Any] = {"arm": arm, "cmd": cmd}
        if opening is not None:
            kwargs["opening"] = float(opening)
        return self._stateful("set_gripper", kwargs, lambda p: GripperResult(
            arm=arm, opening=float(p.get("opening", 0.0)),
            holding=p.get("holding"), width_m=float(p.get("width_m", 0.0)),
        ))

    def home(self, arm: str) -> MotionResult:
        """Return arm(s) to the home pose; arm="left"|"right"|"both".

        Every task contract requires home("both") before delivery.
        """
        return self._stateful("home", {"arm": arm}, lambda p: MotionResult(
            arm=arm, ok=bool(p.get("ok", False)),
            final_dist_m=float(p.get("final_dist_m", 0.0)),
            steps_used=int(p.get("steps_used", 0)),
        ))

    def locate(self, text: str, *, camera: str = "cam_head") -> LocateResult:
        """Locate an object by description (e.g. "red block").

        VISUAL_ESTIMATE evidence: always confirm grasps with set_gripper
        feedback.  ambiguous=True means several instances match; refine the
        description or use another camera instead of guessing.
        """
        payload = self._readonly("locate", {"text": text, "camera": camera})
        center = payload.get("center_xyz")
        return LocateResult(
            found=bool(payload.get("found", False)),
            text=text,
            center_xyz=tuple(float(v) for v in center) if center else None,
            grasp_yaw=float(payload.get("grasp_yaw", 0.0)),
            ambiguous=bool(payload.get("ambiguous", False)),
            candidates=tuple(payload.get("candidates", ())),
        )

    def back_project(self, row: int, col: int, *, camera: str) -> BackProjectResult:
        """Back-project a pixel (row, col) to its world xyz using depth."""
        payload = self._readonly("back_project", {"row": int(row), "col": int(col), "camera": camera})
        return BackProjectResult(
            world_xyz=tuple(float(v) for v in payload.get("world_xyz", (0.0, 0.0, 0.0))),
            valid=bool(payload.get("valid", False)),
        )


__all__ = [
    "ArmState",
    "BackProjectResult",
    "DualArmRobot",
    "GripperResult",
    "LocateResult",
    "MotionResult",
    "NO_VLA_MESSAGE",
    "PRIMITIVE_SETS",
    "RobotBase",
    "ToolError",
    "api_reference",
]
