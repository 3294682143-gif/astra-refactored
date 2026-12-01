"""Offline tests for RobotBase/DualArmRobot with a fake backend (no network)."""
from __future__ import annotations

import json

import pytest

from python.astra_embodied.backend import EpisodeFinished, Ledger, ToolError
from python.astra_embodied.robot_base import ArmState, DualArmRobot, api_reference


class FakeBackend:
    def __init__(self):
        self.solved_flag = False
        self.steps = 0
        self.payloads = {}

    def execute_tool(self, name, input_dict):
        if name in self.payloads:
            return self.payloads[name]
        if name == "view_env_state":
            return {
                "joints": {"left": [0.0] * 6, "right": [0.0] * 6},
                "tcp": {"left": [0.1, 0.2, 0.9], "right": [0.3, 0.2, 0.9]},
                "gripper": {"left": 0.8, "right": 0.8},
                "task": "stack blocks",
                "step": 3,
            }
        if name == "locate":
            return {"found": True, "center_xyz": [0.05, 0.1, 0.78], "grasp_yaw": 15.0,
                    "evidence_tier": "VISUAL_ESTIMATE"}
        if name in {"move_to", "home"}:
            self.steps += 5
            return {"ok": True, "final_dist_m": 0.001, "steps_used": 5,
                    "evidence_tier": "EXACT_KINEMATIC"}
        if name == "set_gripper":
            return {"opening": 0.0, "holding": "red block", "width_m": 0.04,
                    "evidence_tier": "SENSOR_VERIFIED"}
        raise AssertionError(f"unexpected tool {name}")

    def solved(self):
        return self.solved_flag

    def artifact(self, name, step=-1):
        return b"png-bytes"

    def env_steps(self):
        return self.steps

    def cancel(self):
        pass


def make_robot(**kwargs):
    backend = FakeBackend()
    ledger = Ledger()
    return DualArmRobot(backend, ledger=ledger, **kwargs), backend, ledger


def test_state_returns_frozen_arm_state_with_evidence():
    robo, _, _ = make_robot()
    state = robo.state()
    assert isinstance(state, ArmState)
    assert state.task == "stack blocks"
    assert state.evidence_tier == "SENSOR_VERIFIED"
    assert state.tcp["left"] == (0.1, 0.2, 0.9)


def test_locate_returns_center_and_tier():
    robo, _, _ = make_robot()
    result = robo.locate("red block")
    assert result.found
    assert result.center_xyz == (0.05, 0.1, 0.78)
    assert result.evidence_tier == "VISUAL_ESTIMATE"


def test_show_request_queue_and_invalid_camera():
    robo, _, _ = make_robot()
    robo.show("cam_head")
    robo.show("cam_head")
    assert robo._take_show_requests() == ["cam_head"]
    assert robo._take_show_requests() == []
    with pytest.raises(ValueError):
        robo.show("cam_ceiling")


def test_episode_finished_not_swallowed_by_except_exception():
    robo, _, _ = make_robot()
    robo._stop_episode("cancelled")
    with pytest.raises(EpisodeFinished):
        try:
            robo.move_to([0.0, 0.0, 0.9], arm="left")
        except Exception:
            pytest.fail("EpisodeFinished must not be caught by except Exception")


def test_outcome_unknown_latches_and_forbids_replay():
    robo, backend, ledger = make_robot()
    backend.payloads["move_to"] = {"outcome": "OUTCOME_UNKNOWN"}
    with pytest.raises(ToolError):
        robo.move_to([0.0, 0.0, 0.9], arm="left")
    assert ledger.records[-1].outcome == "OUTCOME_UNKNOWN"
    with pytest.raises(EpisodeFinished) as excinfo:
        robo.move_to([0.0, 0.0, 0.9], arm="left")
    assert excinfo.value.reason == "timeout"


def test_gripper_reports_holding_and_width():
    robo, _, _ = make_robot()
    result = robo.set_gripper("left", "close")
    assert result.holding == "red block"
    assert result.width_m == pytest.approx(0.04)


def test_no_vla_primitive_set_refuses_hidden_primitive():
    class VlaRobot(DualArmRobot):
        VLA_PRIMITIVES = ("vla_pick",)

        def vla_pick(self, text: str):
            """Learned pick policy (VLA_HEURISTIC)."""

    robo = VlaRobot(FakeBackend(), primitives="no-vla")
    with pytest.raises(RuntimeError, match="no-VLA"):
        robo.vla_pick("block")
    reference = api_reference(VlaRobot, primitives="no-vla")
    assert "vla_pick" not in reference


def test_ledger_jsonl_export(tmp_path):
    robo, _, ledger = make_robot()
    robo.state()
    robo.move_to([0.0, 0.0, 0.9], arm="left")
    out = tmp_path / "calls.jsonl"
    ledger.write_jsonl(out)
    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == len(ledger.records)
    rows = [json.loads(line) for line in lines]
    assert rows[-1]["tool"] == "move_to"
    assert rows[-1]["evidence_tier"] == "EXACT_KINEMATIC"
    assert rows[-1]["env_steps"] == 5


def test_api_reference_lists_public_primitives_only():
    reference = api_reference(DualArmRobot)
    assert "robo.move_to" in reference
    assert "robo.set_gripper" in reference
    assert "_backend" not in reference
    assert "_take_show_requests" not in reference
