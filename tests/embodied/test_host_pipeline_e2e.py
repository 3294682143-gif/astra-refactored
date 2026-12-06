"""P1 review fix: Host-side v1.5 session integration (protocol + dispatch + latch).

Simulates the exact Node->Host frame sequence of an embodied session:
initialize -> float precheck -> cell -> verify -> (disconnect latch -> no replay).
Every frame goes through the real parse_frame + AgentHost.on_embodied dispatch.
"""
from __future__ import annotations

import json

import pytest

from python.astra_bridge.agent_host import AgentHost
from python.astra_bridge.agent_protocol import load_v15_manifest
from python.astra_bridge.p0_probe import ProbeError
from python.astra_bridge.p0_protocol import ProtocolError, parse_frame
from python.astra_bridge.embodied_host_bridge import EmbodiedHostBridge

V15 = "1.5-embodied-agentarts"


def make_host():
    host = AgentHost.__new__(AgentHost)
    host.session_id = "sess-e2e"
    host.problem_hash = "0" * 64
    host._embodied_bridge = None
    host.embodied_outcome_unknown = False
    host.remaining_ms = lambda: 100000
    host._emit = lambda *args, **kwargs: None
    host._common = lambda: {"sessionId": host.session_id}
    host.proc = None
    sent = []
    host.send = lambda proc, payload, method: sent.append(payload)
    return host, sent


def frame(method, params, frame_id="req-1"):
    payload = {"jsonrpc": "2.0", "id": frame_id, "method": method,
               "params": {"protocolVersion": V15, "sessionId": "sess-e2e", **params}}
    return json.dumps(payload, allow_nan=False).encode("utf-8")


def test_full_embodied_session_flow_with_float_coords():
    manifest = load_v15_manifest()
    host, sent = make_host()

    # 1. Float-bearing precheck frame (the exact kind that was rejected before).
    #    Coordinates are inside the verified reachable envelope (y<=0.05).
    parsed = parse_frame(frame("embodied.kinematic_precheck",
                               {"arm": "left", "target_xyz": [0.05, 0.0, 0.805], "pitch": 45}), manifest)
    host.on_embodied(parsed["id"], parsed["params"], parsed["method"])
    assert sent[-1]["result"]["result"]["reachable"] is True
    assert sent[-1]["result"]["result"]["evidence_tier"] == "EXACT_KINEMATIC"

    # 2. Cell execution through the same parsed-frame channel.
    parsed = parse_frame(frame("embodied.cell_execute",
                               {"code": "x = 41", "task_family": "stack_blocks"}, "req-2"), manifest)
    host.on_embodied(parsed["id"], parsed["params"], parsed["method"])
    assert sent[-1]["result"]["result"]["exception"] is None

    # 3. Scene verification returns obligation states.
    parsed = parse_frame(frame("embodied.verify_scene", {}, "req-3"), manifest)
    host.on_embodied(parsed["id"], parsed["params"], parsed["method"])
    assert "open_obligations" in sent[-1]["result"]["result"]

    # 4. After an OUTCOME_UNKNOWN latch, no further stateful replay is allowed.
    host.embodied_outcome_unknown = True
    with pytest.raises(ProbeError):
        host.on_embodied("req-4", {"sessionId": "sess-e2e"}, "embodied.observe")


def test_non_finite_and_unknown_method_rejected():
    manifest = load_v15_manifest()
    # NaN in coordinates must be rejected before reaching the Host.
    bad = frame("embodied.kinematic_precheck", {"arm": "left", "target_xyz": [0.1, 0.2, 0.805], "pitch": 45})
    text = bad.decode("utf-8").replace("0.805", "NaN")
    with pytest.raises(ProtocolError) as excinfo:
        parse_frame(text.encode("utf-8"), manifest)
    assert excinfo.value.args[0] == "NON_FINITE_NUMBER"
    # Unknown embodied methods never reach the bridge (tested on a real bridge).
    bridge = EmbodiedHostBridge()
    with pytest.raises(ValueError):
        bridge.handle("embodied.delete_everything", {})
    bridge.close()


class FakeEmbodiedChatClient:
    """In-memory chat client driving the REAL Python Host <-> Node v1.5 subprocess."""

    def __init__(self, *, reject_r0_forever: bool = False):
        self.reject_r0_forever = reject_r0_forever
        self.planner_revisions: list[dict] = []
        self._exec_steps = [
            json.dumps({"action": "precheck", "arm": "left", "target_xyz": [0.0, 0.05, 0.805], "pitch": 45}),
            json.dumps({
                "action": "cell",
                "code": (
                    "def pick_place(text, target):\n"
                    "    loc = robo.locate(text)\n"
                    "    c = list(loc.center_xyz)\n"
                    "    robo.move_to([c[0], c[1], c[2] + 0.10], arm='left', pitch=45, path='direct')\n"
                    "    robo.move_to(c, arm='left', pitch=45, path='direct')\n"
                    "    g = robo.set_gripper('left', 'close')\n"
                    "    assert g.holding, text\n"
                    "    robo.move_to([c[0], c[1], c[2] + 0.10], arm='left', pitch=45, path='direct')\n"
                    "    robo.move_to([target[0], target[1], target[2] + 0.10], arm='left', pitch=45, path='direct')\n"
                    "    robo.move_to(list(target), arm='left', pitch=45, path='direct')\n"
                    "    robo.set_gripper('left', 'open')\n"
                ),
            }),
            json.dumps({"action": "cell", "code": "pick_place('red block', (0.0, 0.05, 0.785))"}),
            json.dumps({"action": "cell", "code": "pick_place('yellow block', (0.0, 0.05, 0.825))"}),
            json.dumps({"action": "cell", "code": "pick_place('blue block', (0.0, 0.05, 0.865))"}),
            json.dumps({"action": "cell", "code": "robo.home('both')"}),
            json.dumps({"action": "finish"}),
        ]

    def chat(self, messages, temperature=0.2, max_tokens=8192, **kwargs):
        system = messages[0]["content"]
        user = json.loads(messages[1]["content"])
        if "M1 task-contract planner" in system:
            if "previousPlan" in user:
                self.planner_revisions.append(user)
                content = "Revised plan: locate red/yellow/blue before each grasp, pitch=45, home('both')."
            else:
                content = "Initial plan: locate blocks, precheck, pick_place, home('both')."
        elif "scene-grounding safety reviewer" in system:
            rev = user.get("revision", 0)
            if self.reject_r0_forever or rev == 0:
                content = "VERDICT: ISSUES\nRe-locate red block before stacking yellow"
            else:
                content = "VERDICT: PASS"
        elif "kinematic safety reviewer" in system or "skill/MCP coverage reviewer" in system:
            content = "VERDICT: ISSUES\nunsafe" if self.reject_r0_forever else "VERDICT: PASS"
        elif "Answer with one JSON action" in system:
            content = self._exec_steps.pop(0) if self._exec_steps else json.dumps({"action": "finish"})
        else:
            raise AssertionError(f"unexpected system prompt: {system[:120]}")
        return {
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }


def test_real_subprocess_host_node_embodied_solved_with_r0_feedback_and_float_precheck(tmp_path, monkeypatch):
    import user_agent
    from python.astra_embodied import rsi_distiller

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path / "rsi_skills")
    client = FakeEmbodiedChatClient()
    agent = user_agent.ReasoningAgent(
        client=client,
        engine="ts",
        domain="embodied",
        task_family="stack_blocks",
        seed=0,
        max_model_calls=24,
        max_r0=2,
        max_cells=16,
        max_prechecks=16,
    )
    result = agent.solve("stack the red, yellow and blue blocks into a tower and home both arms")
    assert result["runStatus"] == "SOLVED", result
    assert result["strictAcceptance"] == "PERFORMED"
    assert result["candidate_verified"] is False
    assert result["openObligations"] == []
    assert result["r0Revisions"] == 1
    assert result["prechecks"] == 1
    assert result["cells"] == 5
    assert result["childReaped"] is True
    assert client.planner_revisions, "R0 feedback must drive an M1 revision call"
    assert "Re-locate red block before stacking yellow" in client.planner_revisions[0]["r0Feedback"]["SCENE_GROUNDING"]
    kinds = [ev["kind"] for ev in result["events"]]
    for expected in ("CONTRACT", "M1_PLAN", "R0_REVIEW", "CONTRACT_REVISED",
                     "KINEMATIC_CHECK", "PYTHON_CELL", "MOTION_RECEIPT", "RSI_DISTILL", "FINAL"):
        assert expected in kinds, expected


def test_real_subprocess_embodied_math_asset_uses_exact_mcp_operator(tmp_path, monkeypatch):
    import user_agent
    from python.astra_embodied import rsi_distiller

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path / "rsi_skills")
    client = FakeEmbodiedChatClient()
    client._exec_steps.insert(0, json.dumps({
        "action": "math_asset",
        "assetId": "solve_linear",
        "input": {"a": 2, "b": 1, "c": 5},
    }))
    agent = user_agent.ReasoningAgent(
        client=client,
        engine="ts",
        domain="embodied",
        task_family="stack_blocks",
        seed=0,
        max_model_calls=24,
        max_r0=2,
        max_cells=16,
        max_prechecks=16,
    )
    result = agent.solve("stack the blocks after solving 2*x + 1 = 5")
    assert result["runStatus"] == "SOLVED", result
    math_events = [event for event in result["events"] if event["kind"] == "MATH_ASSET"]
    assert len(math_events) == 1
    assert math_events[0]["data"]["result"]["answer"]["x"] == "2"


def test_real_subprocess_host_node_embodied_withheld_on_r0_unresolved(tmp_path, monkeypatch):
    import user_agent
    from python.astra_embodied import rsi_distiller

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path / "no-certified-skills")
    client = FakeEmbodiedChatClient(reject_r0_forever=True)
    agent = user_agent.ReasoningAgent(
        client=client,
        engine="ts",
        domain="embodied",
        task_family="stack_blocks",
        seed=0,
        max_model_calls=24,
        max_r0=1,
        max_cells=16,
        max_prechecks=16,
    )
    result = agent.solve("stack the blocks")
    assert result["runStatus"] == "WITHHELD"
    assert result["strictAcceptance"] == "NOT_PERFORMED"
    assert result["cells"] == 0
    assert result["prechecks"] == 0
    assert result["childReaped"] is True


class FailedTransportChatClient:
    def __init__(self, mode):
        self.mode = mode
        self.calls = 0

    def chat(self, **kwargs):
        self.calls += 1
        if self.mode == "unknown":
            raise RuntimeError("local deterministic transport failure")
        return {
            "choices": [{
                "index": 0,
                "finish_reason": "length",
                "message": {"role": "assistant", "content": "partial plan"},
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


@pytest.mark.parametrize(
    ("mode", "expected_unknown", "expected_calls"),
    [("unknown", True, 1), ("truncated", False, 3)],
)
def test_real_subprocess_embodied_noncomplete_model_bounds_truncation_retries(
    tmp_path, monkeypatch, mode, expected_unknown, expected_calls,
):
    import user_agent
    from python.astra_embodied import rsi_distiller

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path / "no-certified-skills")
    client = FailedTransportChatClient(mode)
    agent = user_agent.ReasoningAgent(
        client=client,
        engine="ts",
        domain="embodied",
        backend="cpu",
        task_family="stack_blocks",
        seed=0,
        max_model_calls=8,
        max_r0=1,
        problem_seconds=30,
    )
    result = agent.solve("stack the blocks")
    assert result.get("code") is None, result
    assert result["runStatus"] == "WITHHELD", result
    assert result["outcomeUnknown"] is expected_unknown
    assert result["cells"] == 0
    assert result["prechecks"] == 0
    assert result["metrics"]["logical_model_calls"] == expected_calls
    assert client.calls == expected_calls
    assert result["childReaped"] is True


def test_host_rejects_forged_solved_without_verified_scene():
    manifest = load_v15_manifest()
    host, _sent = make_host()
    host.manifest = manifest
    host._is_embodied = True
    host._embodied_last_verified_solved = False
    host.max_model_calls = 10
    host.model_requests = 1
    host.resume_model_offset = 0
    host.callback_done = True
    host.expected = ("host-2", "session.solve")
    forged = {
        "jsonrpc": "2.0",
        "id": "host-2",
        "result": {
            "protocolVersion": V15,
            "sessionId": "sess-e2e",
            "summary": {
                "mode": "TS_PREVIEW",
                "targetEnvironment": "TARGET_UNVERIFIED",
                "sessionId": "sess-e2e",
                "status": "candidate",
                "finalResponse": "SOLVED",
                "candidateVerified": False,
                "strictAcceptance": "NOT_PERFORMED",
                "policy": "BEST_EFFORT",
                "reason": "BEST_EFFORT_CANDIDATE",
                "modelCalls": 1,
                "effectCalls": 0,
                "workUnits": 1,
                "reviewCalls": 0,
                "repairCalls": 0,
                "stopReason": "COMPLETE",
                "catalogCalls": 0,
                "methodLoads": 0,
                "unresolvedObligations": [],
            },
            "candidateRequestId": None,
            "trace": [],
            "sessionLog": [],
            "embodiedResult": {
                "runStatus": "SOLVED",
                "strictAcceptance": "PERFORMED",
                "openObligations": [],
                "cells": 1,
                "prechecks": 0,
                "r0Revisions": 0,
                "outcomeUnknown": False,
            },
        },
    }
    with pytest.raises(ProbeError):
        host.on_solve_result(forged)


def test_rsi_distiller_rejects_path_traversal_skill_name():
    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService
    from python.astra_embodied.rsi_distiller import distill_from_session

    service = ZygosEmbodiedMcpService()
    outcome = distill_from_session(service, "s-bad", "stack_blocks", "../escape")
    assert outcome["admitted"] is False
    assert outcome["reason"] == "invalid skill_name"
    service.close()
