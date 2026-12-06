"""Dual-kernel live runner accounting regressions (no network or credentials)."""
from __future__ import annotations

from scripts.compose_demo_video import _duration_resample, _replay
from scripts.run_dual_kernel_live import _result_events, _run_accounting, _rsi_reused


class FakeClient:
    def __init__(self, rows):
        self.rows = rows

    def snapshot(self):
        return self.rows


class ForbiddenClient:
    def snapshot(self):
        raise AssertionError("exact run metrics must not fall back to the client")


def test_exact_zero_calls_and_tokens_are_not_lost_to_boolean_fallback():
    result = {"metrics": {
        "logical_model_calls": 0,
        "exact_tokens": 0,
        "reported_tokens": 180,
        "is_token_estimated": False,
        "unknown_usage_requests": 0,
    }}
    assert _run_accounting(result, ForbiddenClient()) == (0, 0)


def test_client_journal_is_deduplicated_and_estimated_metrics_are_not_used():
    rows = [
        {"sessionId": "s", "requestId": "model-1", "state": "LOCALLY_RETURNED"},
        {"sessionId": "s", "requestId": "model-1", "state": "REMOTE_TERMINAL_CONFIRMED",
         "usage": {"total_tokens": 11}},
        {"sessionId": "s", "requestId": "model-2", "state": "REMOTE_TERMINAL_CONFIRMED",
         "usage": {"total_tokens": 22}},
    ]
    result = {"metrics": {"reported_tokens": 999, "is_token_estimated": True}}
    assert _run_accounting(result, FakeClient(rows)) == (2, 33)


def test_missing_client_usage_stays_unknown_instead_of_fabricating_zero():
    rows = [{"sessionId": "s", "requestId": "model-1",
             "state": "REMOTE_TERMINAL_CONFIRMED", "usage": None}]
    assert _run_accounting({"metrics": {}}, FakeClient(rows)) == (1, None)


def test_empty_client_journal_proves_zero_calls_and_zero_tokens():
    assert _run_accounting({"metrics": {}}, FakeClient([])) == (0, 0)


def test_failed_run_preserves_observed_host_events_without_replacing_final_events():
    observed = [{"kind": "model_returned", "transportStatus": "UNKNOWN"}]
    assert _result_events({"status": "unsolved"}, observed) is observed
    assert _result_events({"events": None}, observed) is observed
    final = [{"kind": "FINAL", "data": {"status": "WITHHELD"}}]
    assert _result_events({"events": final}, observed) is final
    assert _result_events({"events": []}, observed) == []


def test_rsi_reused_requires_an_explicit_successful_reuse_event():
    assert _rsi_reused({"events": [
        {"kind": "RSI_REUSE", "data": {"solved": True}},
    ]}) is True
    assert _rsi_reused({"events": [
        {"kind": "RSI_REUSE", "data": {"solved": False}},
        {"kind": "FINAL", "data": {"status": "SOLVED"}},
    ]}) is False


def test_video_duration_resample_extends_short_and_bounds_long_sequences():
    short = [object(), object(), object()]
    extended = _duration_resample(short, target_s=15.0)
    assert len(extended) == 300
    assert extended[0] is short[0] and extended[-1] is short[-1]
    assert all(any(frame is source for source in short) for frame in extended)

    reduced = _duration_resample(list(range(301)), target_s=15.0)
    assert len(reduced) == 300
    assert reduced[0] == 0 and reduced[-1] == 300
    assert _duration_resample([], target_s=15.0) == []


def test_libero_replay_uses_toolkit_owned_frames(monkeypatch):
    from types import SimpleNamespace

    from python.astra_embodied import backend_factory, cell_sandbox

    codes = []
    closed = []

    class FakeSandbox:
        def __init__(self, robot):
            self.robot = robot

        def execute_cell(self, session_id, code, timeout_s=30):
            codes.append((session_id, code, timeout_s))
            return SimpleNamespace(ok=True, outcome=None)

        def close_all(self):
            closed.append(True)

    frames = [object(), object()]
    primitives = SimpleNamespace(frame_slice=lambda start: frames if start == 0 else [])
    backend = SimpleNamespace(
        _toolkit=SimpleNamespace(_primitives=primitives),
        verify_physical=lambda: {"solved": True},
    )
    monkeypatch.setattr(backend_factory, "create_backend", lambda *args, **kwargs: backend)
    monkeypatch.setattr(cell_sandbox, "StatefulRobotCellSandbox", FakeSandbox)

    record = {
        "metrics": {"backend": "libero", "task_family": "libero_object_swap:task1", "seed": 0},
        "cell_history": ["model cell"],
    }
    actual_frames, judge, kind = _replay(record)

    assert actual_frames == frames
    assert judge == {"solved": True}
    assert kind == "libero"
    assert codes == [("replay-session", "model cell", 30)]
    assert closed == [True]
