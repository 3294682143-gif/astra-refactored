"""P1 review fix: v1.5 Host<->Node protocol + embodied RPC integration tests.

Covers manifest validation, method classification, on_embodied dispatch with
authoritative identity rebinding, unknown-method refusal and the R-3
OUTCOME_UNKNOWN latch (no replay).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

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


def test_v15_manifest_loads_with_sixteen_methods():
    manifest = load_v15_manifest()
    assert manifest["protocolVersion"] == AGENT_HOST_V15_EMBODIED_VERSION
    assert len(manifest["methods"]) == 16
    for method in ("embodied.observe", "embodied.kinematic_precheck", "embodied.cell_execute",
                   "embodied.verify_scene", "embodied.distill_skill", "embodied.try_rsi_reuse",
                   "embodied.math_asset"):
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


def test_try_rsi_reuse_bridge_maps_method_and_backend_tier():
    calls = []

    class FakeService:
        def call(self, name, arguments):
            calls.append((name, arguments))
            return {"solved": False, "backend_tier": "tier1_cpu"}

        def close(self):
            pass

    bridge = EmbodiedHostBridge(service=FakeService())
    result = bridge.handle("embodied.try_rsi_reuse", {
        "sessionId": "sess-v15",
        "taskFamily": "stack_blocks",
        "backendTier": "tier1_cpu",
        "seed": 7,
    })
    assert result["solved"] is False
    assert calls == [("embodied_try_rsi_reuse", {
        "session_id": "sess-v15",
        "task_family": "stack_blocks",
        "backend_tier": "tier1_cpu",
        "seed": 7,
    })]
    bridge.close()


def test_host_rejects_session_alias_before_bridge_dispatch():
    host, _sent = make_host()

    class FakeBridge:
        def handle(self, method, params):
            raise AssertionError("a foreign session alias must never reach the bridge")

    host._embodied_bridge = FakeBridge()
    with pytest.raises(ProbeError):
        host.on_embodied("f1", {
            "sessionId": "sess-v15",
            "session_id": "other-session",
        }, "embodied.verify_scene")


def test_embodied_receipts_preserve_error_and_unknown_without_fake_evidence():
    host, sent = make_host()

    class FakeBridge:
        def __init__(self):
            self.result = {"error": "boom", "isError": True}

        def handle(self, method, params):
            return self.result

    bridge = FakeBridge()
    host._embodied_bridge = bridge
    host.on_embodied("f1", {"sessionId": "sess-v15"}, "embodied.observe")
    receipt = sent[-1]["result"]["receipts"][0]
    assert receipt["outcome"] == "ERROR"
    assert receipt["evidenceTier"] is None

    bridge.result = {
        "outcome": "OUTCOME_UNKNOWN",
        "open_obligations": [],
        "judge": {"solved": True},
    }
    host.on_embodied("f2", {"sessionId": "sess-v15"}, "embodied.verify_scene")
    receipt = sent[-1]["result"]["receipts"][0]
    assert receipt["outcome"] == "UNKNOWN"
    assert host._embodied_last_verified_solved is False
    assert host.embodied_outcome_unknown is True


def test_rsi_reuse_propagates_unknown_without_verifying_or_replaying(tmp_path, monkeypatch):
    from python.astra_embodied import rsi_distiller
    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path)
    (tmp_path / "safe.json").write_text(json.dumps({
        "task_family": "stack_blocks",
        "skill_name": "safe",
        "admitted": True,
        "backend_tier": "tier1_cpu",
    }), encoding="utf-8")
    (tmp_path / "safe.py").write_text("def run(robo):\n    robo.home('both')\n", encoding="utf-8")
    service = ZygosEmbodiedMcpService(backend_kind="cpu")
    calls = []

    def unknown_cell(params):
        calls.append(params["session_id"])
        service.sessions[params["session_id"]] = SimpleNamespace(cell_history=["run(robo)"])
        return {"outcome": "OUTCOME_UNKNOWN"}

    def forbidden_verify(_params):
        raise AssertionError("verification after OUTCOME_UNKNOWN is forbidden")

    monkeypatch.setattr(service, "_python_cell", unknown_cell)
    monkeypatch.setattr(service, "_verify_scene", forbidden_verify)
    result = service._try_rsi_reuse({"session_id": "s", "task_family": "stack_blocks"})
    assert result["outcome"] == "OUTCOME_UNKNOWN"
    assert result["solved"] is False
    assert result["cell_history"] == ["run(robo)"]
    assert calls == ["s:rsi-reuse-1"]


def test_rsi_reuse_nested_unknown_and_repeated_call_are_fail_closed(tmp_path, monkeypatch):
    from python.astra_embodied import rsi_distiller
    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path)
    (tmp_path / "safe.json").write_text(json.dumps({
        "task_family": "stack_blocks",
        "skill_name": "safe",
        "admitted": True,
        "backend_tier": "tier1_cpu",
    }), encoding="utf-8")
    (tmp_path / "safe.py").write_text("def run(robo):\n    robo.home('both')\n", encoding="utf-8")
    service = ZygosEmbodiedMcpService(backend_kind="cpu")
    calls = []

    def complete_cell(params):
        calls.append(params["session_id"])
        service.sessions[params["session_id"]] = SimpleNamespace(cell_history=["run(robo)"])
        return {"outcome": "COMPLETE"}

    monkeypatch.setattr(service, "_python_cell", complete_cell)
    monkeypatch.setattr(service, "_verify_scene", lambda _params: {
        "outcome": "OUTCOME_UNKNOWN",
        "open_obligations": [],
        "judge": {"solved": True},
    })
    result = service._try_rsi_reuse({"session_id": "s", "task_family": "stack_blocks"})
    assert result["outcome"] == "OUTCOME_UNKNOWN"
    assert result["solved"] is False
    repeated = service._try_rsi_reuse({"session_id": "s", "task_family": "stack_blocks"})
    assert repeated["reason"] == "fresh reuse session already used"
    assert calls == ["s:rsi-reuse-1"]

    occupied = ZygosEmbodiedMcpService(backend_kind="cpu")
    occupied.sessions["occupied:rsi-reuse-1"] = SimpleNamespace(cell_history=["old"])
    collision = occupied._try_rsi_reuse({
        "session_id": "occupied", "task_family": "stack_blocks",
    })
    assert collision["solved"] is False
    assert collision["reason"] == "fresh reuse session already used"


def test_host_allows_only_one_pre_execution_rsi_reuse():
    host, _sent = make_host()

    class FakeBridge:
        def handle(self, method, params):
            if method == "embodied.cell_execute":
                return {"outcome": "COMPLETE", "solved": False}
            return {"solved": False, "reason": "no certified skill"}

    host._embodied_bridge = FakeBridge()
    params = {"sessionId": "sess-v15", "taskFamily": "stack_blocks"}
    host.on_embodied("reuse-1", params, "embodied.try_rsi_reuse")
    with pytest.raises(ProbeError):
        host.on_embodied("reuse-2", params, "embodied.try_rsi_reuse")

    other, _sent = make_host()
    other._embodied_bridge = FakeBridge()
    other.on_embodied("cell-1", {"sessionId": "sess-v15", "code": "x=1"},
                      "embodied.cell_execute")
    with pytest.raises(ProbeError):
        other.on_embodied("reuse-after-cell", params, "embodied.try_rsi_reuse")


def test_bridge_rejects_conflicting_aliases():
    bridge = EmbodiedHostBridge()
    with pytest.raises(ValueError):
        bridge.handle("embodied.try_rsi_reuse", {
            "session_id": "same",
            "taskFamily": "stack_blocks",
            "task_family": "other_task",
        })
    bridge.close()


def test_bridge_rejects_unlisted_method():
    bridge = EmbodiedHostBridge()
    with pytest.raises(ValueError):
        bridge.handle("embodied.delete_everything", {})
    bridge.close()
