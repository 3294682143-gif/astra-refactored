"""Backend capability profile + MCP dispatch tests (Phase 1, dual-simulation)."""
from __future__ import annotations

from python.astra_embodied.backend_profiles import (
    ARX5_DUAL_ARM_PROFILE,
    LIBERO_FRANKA_PROFILE,
    get_backend_profile,
    profile_to_dict,
)
from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService


def test_dual_arm_profile_keeps_strict_gates():
    profile = get_backend_profile("mujoco")
    assert profile is ARX5_DUAL_ARM_PROFILE
    assert profile.arm_mode == "dual"
    assert profile.precheck_mode == "arx5_ik"
    assert profile.terminal_success_closes_homing is False


def test_libero_profile_terminal_semantics():
    profile = get_backend_profile("libero")
    assert profile is LIBERO_FRANKA_PROFILE
    assert profile.arm_mode == "single"
    assert profile.precheck_mode == "franka_workspace"
    assert profile.terminal_success_closes_homing is True
    assert profile.recommended_step_max_m <= 0.30


def test_profile_fallback_and_observation_dict():
    assert get_backend_profile(None) is ARX5_DUAL_ARM_PROFILE
    assert get_backend_profile("unknown") is ARX5_DUAL_ARM_PROFILE
    data = profile_to_dict(get_backend_profile("libero"))
    assert data["arm_mode"] == "single"
    assert "workspace_bounds" in data and "prompt_constraints" in data


def test_franka_precheck_via_mcp_server():
    service = ZygosEmbodiedMcpService(backend_kind="libero")
    ok = service._precheck({"session_id": None, "target_xyz": [0.0, 0.05, 0.10], "arm": "left"})
    assert ok["profile"] == "franka_workspace" and ok["reachable"] is True
    below = service._precheck({"session_id": None, "target_xyz": [0.0, 0.05, -0.10], "arm": "left"})
    assert below["reachable"] is False and below["violations"]


def test_arx5_precheck_unchanged_by_profiles():
    service = ZygosEmbodiedMcpService()
    result = service._precheck({"target_xyz": [0.0, 0.05, 0.785], "arm": "left", "pitch": 45.0})
    assert "reachable" in result and result.get("profile") is None
    assert result["evidence_tier"] == "EXACT_KINEMATIC"
