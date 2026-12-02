"""P0 review fix: v1.5 frames must accept finite floats (embodied coordinates)
while NaN/Infinity stay rejected and older protocols stay float-free.  Includes
the Host-side pipeline: a real float-bearing precheck frame reaches on_embodied.
"""
from __future__ import annotations

import json

import pytest

from python.astra_bridge.agent_host import AgentHost
from python.astra_bridge.agent_protocol import load_v15_manifest
from python.astra_bridge.p0_protocol import ProtocolError, parse_frame

V15 = "1.5-embodied-agentarts"


def float_frame(xyz=(0.1, 0.2, 0.805)) -> bytes:
    payload = {
        "jsonrpc": "2.0", "id": "req-1", "method": "embodied.kinematic_precheck",
        "params": {
            "protocolVersion": V15, "sessionId": "sess-float", "arm": "left",
            "target_xyz": list(xyz), "pitch": 45, "yaw": 0,
        },
    }
    return json.dumps(payload, allow_nan=False).encode("utf-8")


def test_v15_float_coordinates_accepted_and_parsed_exactly():
    manifest = load_v15_manifest()
    result = parse_frame(float_frame(), manifest)
    assert result["params"]["target_xyz"] == [0.1, 0.2, 0.805]
    assert result["params"]["protocolVersion"] == V15
    assert result["method"] == "embodied.kinematic_precheck"


def test_v15_rejects_nan_and_infinity():
    manifest = load_v15_manifest()
    for bad in ("NaN", "Infinity", "-Infinity"):
        text = float_frame().decode("utf-8").replace("0.805", bad)
        with pytest.raises(ProtocolError) as excinfo:
            parse_frame(text.encode("utf-8"), manifest)
        assert excinfo.value.args[0] == "NON_FINITE_NUMBER"


def test_v13_still_rejects_float_tokens():
    with pytest.raises(ProtocolError) as excinfo:
        parse_frame(float_frame(), {"protocolVersion": "1.3-agent-loop-preview"})
    assert excinfo.value.args[0] == "FLOAT_TOKEN"


def test_v14_float_parsing_not_regressed():
    # v1.4 also accepts finite floats; any failure must NOT be FLOAT_TOKEN.
    manifest = load_v15_manifest()
    v14_manifest = dict(manifest)
    v14_manifest["protocolVersion"] = "1.4-unified-math-assets"
    try:
        parse_frame(float_frame(), v14_manifest)
    except ProtocolError as exc:
        assert exc.args[0] != "FLOAT_TOKEN", "v1.4 float acceptance regressed"


def make_host():
    host = AgentHost.__new__(AgentHost)
    host.session_id = "sess-float"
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


def test_v15_float_frame_reaches_host_precheck_pipeline():
    """The same float frame a Node caller sends is parsed and dispatched."""
    manifest = load_v15_manifest()
    parsed = parse_frame(float_frame((0.05, 0.0, 0.805)), manifest)
    host, sent = make_host()
    host.on_embodied(parsed["id"], parsed["params"], parsed["method"])
    assert sent, "host must answer on the same channel"
    result = sent[0]["result"]["result"]
    assert result["reachable"] is True
    assert result["evidence_tier"] == "EXACT_KINEMATIC"
    assert abs(result["pos_err_m"]) < 0.01
