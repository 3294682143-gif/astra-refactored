# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Backend factory: Tier-1 CPU kinematics vs Tier-2 MuJoCo rigid physics.

Resolution order for the backend kind: explicit argument >
``ASTRA_EMBODIED_BACKEND`` environment variable > ``"cpu"``.  ``"mujoco"`` is
fail-closed: when the package (or the Tier-2 module) is unavailable a
:class:`BackendUnavailableError` is raised — never a silent downgrade that
would disguise kinematic simulation as real rigid-body physics.  ``"auto"``
prefers MuJoCo when importable and honestly falls back to Tier-1 otherwise.
"""
from __future__ import annotations

import os

from .backend import Backend
from .sim_backend_cpu import CpuTabletopDualArmBackend

BACKEND_MODES = ("cpu", "mujoco", "auto")
BACKEND_ENV_VAR = "ASTRA_EMBODIED_BACKEND"
BACKEND_TIERS = {"cpu": "tier1_cpu", "mujoco": "tier2_mujoco"}


class BackendUnavailableError(RuntimeError):
    """An explicitly requested backend cannot be constructed (fail-closed)."""


def resolve_backend_kind(explicit: str | None = None) -> str:
    """Explicit argument > ASTRA_EMBODIED_BACKEND > 'cpu'."""
    kind = str(explicit or os.environ.get(BACKEND_ENV_VAR, "cpu")).strip().lower()
    if kind not in BACKEND_MODES:
        raise ValueError(f"unknown backend {kind!r}; expected one of {BACKEND_MODES}")
    return kind


def mujoco_available() -> bool:
    """Whether the mujoco package imports in this environment."""
    try:
        import mujoco  # noqa: F401
    except ImportError:
        return False
    return True


def _load_mujoco_backend_class():
    from .sim_backend_mujoco import MujocoTabletopDualArmBackend

    return MujocoTabletopDualArmBackend


def create_backend(task_family: str = "stack_blocks", *, seed: int = 0,
                   backend: str | None = None, record_video: bool = False,
                   **kwargs) -> Backend:
    """Create a backend and tag it with ``backend_kind`` / ``backend_tier``.

    ``record_video`` only applies to the Tier-2 native renderer; the Tier-1
    video path (scripts/render_embodied_video.py) is unchanged.
    """
    kind = resolve_backend_kind(backend)
    if kind == "auto":
        kind = "mujoco" if mujoco_available() else "cpu"
    if kind == "mujoco":
        try:
            backend_cls = _load_mujoco_backend_class()
        except ImportError as exc:
            raise BackendUnavailableError(
                "backend 'mujoco' requested but unavailable: "
                f"{exc}. Install the mujoco package or use backend='cpu'/'auto'."
            ) from exc
        instance = backend_cls(task_family, seed=seed, record_video=record_video, **kwargs)
    else:
        instance = CpuTabletopDualArmBackend(task_family, seed=seed, **kwargs)
    instance.backend_kind = kind
    instance.backend_tier = BACKEND_TIERS[kind]
    return instance


__all__ = ["BACKEND_ENV_VAR", "BACKEND_MODES", "BACKEND_TIERS", "BackendUnavailableError",
           "create_backend", "mujoco_available", "resolve_backend_kind"]
