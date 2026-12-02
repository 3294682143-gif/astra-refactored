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
