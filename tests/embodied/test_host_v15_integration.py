"""P1 review fix: v1.5 Host<->Node protocol + embodied RPC integration tests.

Covers manifest validation, method classification, on_embodied dispatch with
authoritative identity rebinding, unknown-method refusal and the R-3
OUTCOME_UNKNOWN latch (no replay).
"""
from __future__ import annotations

import pytest

from python.astra_bridge.agent_host import AgentHost
from python.astra_bridge.p0_probe import ProbeError
from python.astra_bridge.agent_protocol import (
    AGENT_HOST_V15_EMBODIED_METHODS,
    AGENT_HOST_V15_EMBODIED_VERSION,
    ProtocolError,
    classify_method,
    load_v15_manifest,
    validate_manifest,
)
from python.astra_bridge.embodied_host_bridge import EmbodiedHostBridge


def test_v15_manifest_loads_with_fourteen_methods():
    manifest = load_v15_manifest()
    assert manifest["protocolVersion"] == AGENT_HOST_V15_EMBODIED_VERSION
    assert len(manifest["methods"]) == 14
    for method in ("embodied.observe", "embodied.kinematic_precheck", "embodied.cell_execute",
                   "embodied.verify_scene", "embodied.distill_skill"):
        assert manifest["methods"][method]["direction"] == "node-to-host"
        assert manifest["methods"][method]["kind"] == "request"


def test_validate_manifest_routes_v15_and_rejects_method_mismatch():
    manifest = load_v15_manifest()
    assert validate_manifest(manifest)["protocolVersion"] == AGENT_HOST_V15_EMBODIED_VERSION
    broken = dict(manifest)
    broken["methods"] = {k: v for k, v in manifest["methods"].items() if not k.startswith("embodied.")}
    with pytest.raises(ProtocolError):
        validate_manifest(broken)  # 9 methods cannot claim v1.5


def test_classify_method_accepts_embodied_and_rejects_unknown():
    assert classify_method("embodied.cell_execute") == "embodied.cell_execute"
    assert classify_method("math_asset.execute") == "math_asset.execute"
    with pytest.raises(ProtocolError):
        classify_method("embodied.delete_everything")


def make_host():
    host = AgentHost.__new__(AgentHost)
    host.session_id = "sess-v15"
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


def test_on_embodied_precheck_dispatch_and_identity_rebind():
    host, sent = make_host()
    host.on_embodied("f1", {"sessionId": "sess-v15", "arm": "left",
                            "target_xyz": [0.0, 0.0, 0.805], "pitch": 45},
                     "embodied.kinematic_precheck")
    assert sent, "host must write the result back on the same channel"
    result = sent[0]["result"]["result"]
    assert result["reachable"] is True
    assert result["evidence_tier"] == "EXACT_KINEMATIC"
    with pytest.raises(ProbeError):
        host.on_embodied("f2", {"sessionId": "other-session"}, "embodied.observe")


def test_on_embodied_outcome_unknown_latches_no_replay():
    host, sent = make_host()

    class FakeBridge:
        def handle(self, method, params):
            return {"outcome": "OUTCOME_UNKNOWN"}

    host._embodied_bridge = FakeBridge()
    host.on_embodied("f1", {"sessionId": "sess-v15", "code": "x=1"}, "embodied.cell_execute")
    assert host.embodied_outcome_unknown is True
    with pytest.raises(ProbeError):
        host.on_embodied("f2", {"sessionId": "sess-v15"}, "embodied.observe")


def test_bridge_rejects_unlisted_method():
    bridge = EmbodiedHostBridge()
    with pytest.raises(ValueError):
        bridge.handle("embodied.delete_everything", {})
    bridge.close()
