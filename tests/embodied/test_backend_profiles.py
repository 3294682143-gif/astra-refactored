"""Backend capability profile + MCP dispatch tests (Phase 1, dual-simulation)."""
from __future__ import annotations

import numpy as np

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
    assert profile.recommended_step_max_m <= 0.44
    constraints = "".join(profile.prompt_constraints)
    assert "at most two automatic <=0.22 m segments" in constraints
    assert "may combine locate or set_gripper" in constraints
    assert "never copied initialScene literals" in constraints
    constraints = "".join(profile.prompt_constraints)
    assert "z=center_xyz[2]+0.14..0.16" in constraints
    assert "A->B->A" in constraints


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


def test_libero_move_auto_segments_up_to_two_and_rejects_beyond_limit():
    from python.astra_embodied.sim_backend_libero import LiberoSimulationBackend

    backend = object.__new__(LiberoSimulationBackend)
    backend.terminated = False
    backend._eef = lambda: np.array([0.0, 0.0, 0.1])
    calls = []

    def fake_move_once(d):
        calls.append(d)
        return {"ok": True, "final_dist_m": 0.0, "steps_used": 1}

    backend._move_once = fake_move_once
    accepted = backend._move_to({"xyz": [0.3, 0.0, 0.1]})
    assert accepted["ok"] is True
    assert accepted["segments_used"] == 2
    assert accepted["steps_used"] == 2
    assert accepted["target_xyz"] == [0.3, 0.0, 0.1]
    assert [call["xyz"] for call in calls] == [[0.15, 0.0, 0.1], [0.3, 0.0, 0.1]]

    calls.clear()
    rejected = backend._move_to({"xyz": [0.5, 0.0, 0.1]})
    assert rejected["ok"] is False
    assert rejected["reason"] == "segment_required"
    assert rejected["steps_used"] == 0
    assert rejected["max_cell_move_m"] == 0.44
    assert rejected["max_segment_m"] == 0.22
    assert np.allclose(rejected["next_waypoint_xyz"], [0.43, 0.0, 0.1])
    assert calls == []

    calls.clear()
    short = backend._move_to({"xyz": [0.1, 0.0, 0.1]})
    assert short["ok"] is True and short["segments_used"] == 1
    assert len(calls) == 1
    assert calls[0]["xyz"] == [0.1, 0.0, 0.1]


def test_libero_move_uses_benchmarked_servo_defaults():
    from types import SimpleNamespace

    from python.astra_embodied.sim_backend_libero import LiberoSimulationBackend

    backend = object.__new__(LiberoSimulationBackend)
    backend.terminated = False
    backend._grip_closed = False
    backend._sync_objects = lambda: None
    backend._verify_holding = lambda: None
    calls = []

    def fake_execute(name, payload):
        calls.append((name, payload))
        return SimpleNamespace(result={"log": {"result": {"final_dist_m": 0.008, "steps_used": 3}}})

    backend._rpent = SimpleNamespace(execute_tool=fake_execute)

    result = backend._move_once({"xyz": [0.1, 0.0, 0.1]})

    assert result["ok"] is True and result["steps_used"] == 3
    assert calls == [("move_to", {
        "xyz": [0.1, 0.0, 0.1], "gripper": -1.0,
        "step_clip": 0.035, "max_steps": 50, "tol": 0.012,
    })]


def test_libero_terminal_guards_return_zero_steps_without_dispatch():
    from types import SimpleNamespace

    from python.astra_embodied.sim_backend_libero import LiberoSimulationBackend

    backend = object.__new__(LiberoSimulationBackend)
    backend.terminated = True
    backend.holding = None
    backend._rpent = SimpleNamespace(
        execute_tool=lambda *args: (_ for _ in ()).throw(AssertionError("unexpected physical dispatch"))
    )

    for name in ("move_to", "move_pose", "set_gripper", "home", "release"):
        result = backend.execute_tool(name, {})
        assert result["ok"] is False
        assert result["reason"] == "episode_terminated"
        assert result["steps_used"] == 0
    assert backend._move_once({"xyz": [0.0, 0.0, 0.1]})["steps_used"] == 0
    assert backend._home({})["steps_used"] == 0


def test_libero_home_reports_accumulated_real_steps():
    from python.astra_embodied.sim_backend_libero import LiberoSimulationBackend

    backend = object.__new__(LiberoSimulationBackend)
    backend.terminated = False
    backend._home_eef = np.array([0.1, 0.0, 0.1])
    positions = iter((np.array([0.0, 0.0, 0.1]), np.array([0.1, 0.0, 0.1])))
    backend._eef = lambda: next(positions)
    backend._move_to = lambda payload: {"ok": True, "steps_used": 7}

    result = backend._home({})

    assert result["ok"] is True
    assert result["steps_used"] == 7
