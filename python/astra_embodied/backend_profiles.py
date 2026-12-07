# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Backend capability/obligation profiles (dual-arm ARX-X5 vs single-arm LIBERO).

The two simulators differ in arm topology, workspace conventions and terminal
semantics.  A single ``BackendCapabilityProfile`` keeps those differences in ONE
declarative place instead of scattering ``if backend == "libero"`` hacks through
the control plane (mcp_server / TS loop / R0 reviewers).

Red-line guarantees encoded here:
- ARX-X5 keeps 100% of its existing gates (IK precheck, physical homing).
- LIBERO may close ARMS_HOMED ONLY on a real terminal environment success
  (``terminated=True`` with ``solved=True``); the raw ``judge["arms_homed"]``
  telemetry is still reported truthfully (never fabricated).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class BackendCapabilityProfile:
    backend_kind: str
    arm_mode: str                     # "dual" | "single"
    precheck_mode: str                # "arx5_ik" | "franka_workspace"
    table_z: float
    workspace_bounds: dict[str, list[float]] = field(default_factory=dict)
    recommended_step_max_m: float = 0.25
    terminal_success_closes_homing: bool = False
    prompt_constraints: tuple[str, ...] = ()


ARX5_DUAL_ARM_PROFILE = BackendCapabilityProfile(
    backend_kind="mujoco",
    arm_mode="dual",
    precheck_mode="arx5_ik",
    table_z=0.765,
    workspace_bounds={"x": [-0.7, 0.7], "y": [-0.6, 0.5], "z": [0.765, 1.05]},
    recommended_step_max_m=0.25,
    terminal_success_closes_homing=False,
    prompt_constraints=(
        "Dual-arm ARX-X5: arm='left'|'right' (home also accepts 'both'); pitch=45 for grasp/place/transit; "
        "hover 3 cm above the placement target before opening the gripper, then retreat vertically.",
    ),
)

LIBERO_FRANKA_PROFILE = BackendCapabilityProfile(
    backend_kind="libero",
    arm_mode="single",
    precheck_mode="franka_workspace",
    table_z=0.0,
    workspace_bounds={"x": [-0.45, 0.45], "y": [-0.45, 0.55], "z": [0.0, 0.45]},
    recommended_step_max_m=0.44,
    terminal_success_closes_homing=True,
    prompt_constraints=(
        "Single Franka arm (always arm='left'; home('both') folds back to the initial pose); "
        "grasp at the object body centre of mass (tall bottles slip at the cap); "
        "one move_to per cell may travel <=0.44 m using at most two automatic <=0.22 m segments; "
        "a cell may combine locate or set_gripper with that single move_to; "
        "derive coordinates from current robo.locate(...).center_xyz, never copied initialScene literals; "
        "for a walled container, release over the located cavity centre at z=center_xyz[2]+0.14..0.16; "
        "keep the final target fixed across waypoints; never repeat or backtrack A->B->A; "
        "carry high above any rim and release straight down into the cavity.",
    ),
)

_PROFILES = {
    "cpu": ARX5_DUAL_ARM_PROFILE,
    "mujoco": ARX5_DUAL_ARM_PROFILE,
    "libero": LIBERO_FRANKA_PROFILE,
}


def get_backend_profile(backend_kind: str | None) -> BackendCapabilityProfile:
    """Return the immutable capability profile for a backend kind (default ARX-X5)."""
    return _PROFILES.get(str(backend_kind or "cpu"), ARX5_DUAL_ARM_PROFILE)


def profile_to_dict(profile: BackendCapabilityProfile) -> dict:
    """Read-only observation payload shared with M1/R0 and the Web HUD."""
    return asdict(profile)


__all__ = [
    "ARX5_DUAL_ARM_PROFILE",
    "BackendCapabilityProfile",
    "LIBERO_FRANKA_PROFILE",
    "get_backend_profile",
    "profile_to_dict",
]
