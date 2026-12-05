"""Dual-kernel live runner accounting regressions (no network or credentials)."""
from __future__ import annotations

from scripts.run_dual_kernel_live import _run_accounting, _rsi_reused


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


def test_rsi_reused_requires_an_explicit_successful_reuse_event():
    assert _rsi_reused({"events": [
        {"kind": "RSI_REUSE", "data": {"solved": True}},
    ]}) is True
    assert _rsi_reused({"events": [
        {"kind": "RSI_REUSE", "data": {"solved": False}},
        {"kind": "FINAL", "data": {"status": "SOLVED"}},
    ]}) is False
