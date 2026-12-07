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

BACKEND_MODES = ("cpu", "mujoco", "libero", "auto")
BACKEND_ENV_VAR = "ASTRA_EMBODIED_BACKEND"
BACKEND_TIERS = {"cpu": "tier1_cpu", "mujoco": "tier2_mujoco", "libero": "tier2_libero_mujoco"}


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


def libero_available() -> bool:
    """Whether PyRUA-Lean + the RPent LIBERO stack import in THIS interpreter.

    The LIBERO backend runs ONLY inside the RPent virtual environment (its
    simulator dependencies live there).  Any other environment must fail closed
    instead of silently downgrading to a different simulator.
    """
    try:
        import robosuite  # noqa: F401
        import pyrualean  # noqa: F401
    except ImportError:
        return False
    return True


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
    if kind == "libero":
        if not libero_available():
            raise BackendUnavailableError(
                "backend 'libero' requested but PyRUA-Lean/RPent are not importable. "
                "Run inside the RPent virtual environment (RPent/.venv) with "
                "LIBERO_TYPE=pro ROBOT_PLATFORM=LIBERO MUJOCO_GL=osmesa set."
            )
        from .sim_backend_libero import LiberoSimulationBackend

        # task_family may be "libero_object_swap" or "libero_object_swap:task1".
        suite, _, task_part = task_family.partition(":task")
        task_index = int(task_part) if task_part else 1
        instance = LiberoSimulationBackend(suite=suite, task=task_index, seed=seed,
                                           record_video=record_video, **kwargs)
    elif kind == "mujoco":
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
           "create_backend", "libero_available", "mujoco_available", "resolve_backend_kind"]
