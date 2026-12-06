"""MaaS connector compatibility with the formal three-keyword AgentClient call."""
from __future__ import annotations

import hashlib
import json
import time

import pytest

from mathagent.huawei_maas_client import HuaweiMaasClient, create_maas_client_from_env
from mathagent.runtime.adapter import ProviderRejected, RateLimited, RequestNotDispatched
from mathagent.runtime.response import TerminalDeliveryError
from mathagent.runtime.transport import UnconfirmedTransportFailure
from python.astra_bridge.agent_client import AgentClient
from tests.web_provider_helpers import FakeProviderTransport, FakeStreamingResponse


class OkBrain:
    def chat(self, *, messages, temperature, max_tokens):
        return {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}


def _request():
    messages = [
        {"role": "system", "content": "host"},
        {"role": "user", "content": "{}"},
    ]
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
    return {
        "sessionId": "session-1",
        "problemHash": "0" * 64,
        "requestId": "model-1",
        "phase": "WORK",
        "taskId": "task-1",
        "scopeId": "1" * 64,
        "messages": messages,
        "contextHash": hashlib.sha256(encoded).hexdigest(),
        "contextBytes": len(encoded),
        "remainingMs": 4000,
        "maxTokens": 8192,
    }


def test_maas_connector_accepts_agent_client_call_without_losing_stream_contract(monkeypatch):
    connector = HuaweiMaasClient(api_key="test-only", model="deepseek-v4.1-flash-1017")
    transport = FakeProviderTransport(OkBrain(), endpoint=connector.endpoint)
    monkeypatch.setattr("mathagent.huawei_maas_client.requests.post", transport)

    client = AgentClient(connector)
    result = client.generate(_request(), time.monotonic() + 5.0)

    assert result["transportStatus"] == "COMPLETE"
    assert result["text"] == "OK"
    assert client.blocked is False
    assert client.snapshot()[-1]["usage"]["total_tokens"] == 18
    payload = transport.requests[0]["payload"]
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["chat_template_kwargs"] == {"thinking": False}
    assert payload["temperature"] == 0.2
    assert payload["max_tokens"] == 8192
    assert transport.responses[0].closed is True


def test_maas_connector_supports_enable_thinking_switch_through_environment(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", "test-only")
    monkeypatch.setenv("MODEL_NAME", "glm-5.3")
    monkeypatch.setenv("MAAS_DISABLE_THINKING_KEY", "enable_thinking")
    connector = create_maas_client_from_env()
    transport = FakeProviderTransport(OkBrain(), endpoint=connector.endpoint)
    monkeypatch.setattr("mathagent.huawei_maas_client.requests.post", transport)

    client = AgentClient(connector)
    result = client.generate(_request(), time.monotonic() + 5.0)

    assert result["transportStatus"] == "COMPLETE"
    assert transport.requests[0]["payload"]["chat_template_kwargs"] == {
        "enable_thinking": False,
    }
    assert connector.read_seconds == 180
    with pytest.raises(ValueError, match="thinking or enable_thinking"):
        HuaweiMaasClient(
            api_key="test-only", model="glm-5.3", disable_thinking_key="enable",
        )


def test_maas_connector_reads_usage_only_sse_frame_after_finish_reason(monkeypatch):
    connector = HuaweiMaasClient(api_key="test-only", model="openpangu-2.1-pro")
    terminal = {
        "choices": [
            {"index": 0, "delta": {"content": "OK"}, "finish_reason": "stop"},
        ]
    }
    usage_only = {
        "choices": [],
        "usage": {"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18},
    }
    response = FakeStreamingResponse(
        [
            f"data: {json.dumps(terminal)}\n\n".encode(),
            f"data: {json.dumps(usage_only)}\n\n".encode(),
            b"data: [DONE]\n\n",
        ]
    )
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post", lambda *_args, **_kwargs: response
    )

    client = AgentClient(connector)
    result = client.generate(_request(), time.monotonic() + 5.0)

    assert result["transportStatus"] == "COMPLETE"
    assert result["text"] == "OK"
    assert client.snapshot()[-1]["usage"] == {
        "prompt_tokens": 13,
        "completion_tokens": 5,
        "total_tokens": 18,
    }
    assert connector.last_transport_summary["done_seen"] is True
    assert response.closed is True


def _chat_kwargs(**overrides):
    kwargs = {
        "messages": _request()["messages"],
        "temperature": 0.2,
        "max_tokens": 32,
        "thinking_mode": False,
        "stream": True,
        "timeout": 5.0,
        "cancellation": None,
    }
    kwargs.update(overrides)
    return kwargs


@pytest.mark.parametrize(
    "override",
    [
        {"max_tokens": 0},
        {"thinking_mode": True},
        {"stream": False},
        {"temperature": 0.0},
        {"timeout": 0.0},
    ],
)
def test_maas_connector_rejects_invalid_public_settings_before_dispatch(monkeypatch, override):
    connector = HuaweiMaasClient(api_key="test-only", model="glm-5.3")
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post",
        lambda *_args, **_kwargs: pytest.fail("invalid request must not be dispatched"),
    )

    with pytest.raises(ValueError, match="frozen public chat settings"):
        connector.chat(**_chat_kwargs(**override))


def test_maas_connector_honors_predispatch_cancellation(monkeypatch):
    import threading

    connector = HuaweiMaasClient(api_key="test-only", model="glm-5.3")
    cancellation = threading.Event()
    cancellation.set()
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post",
        lambda *_args, **_kwargs: pytest.fail("cancelled request must not be dispatched"),
    )

    with pytest.raises(RequestNotDispatched):
        connector.chat(**_chat_kwargs(cancellation=cancellation))


def test_maas_connector_constructor_and_environment_factory_bound_timeouts(monkeypatch):
    with pytest.raises(ValueError, match="pass endpoint or base_url"):
        HuaweiMaasClient(
            api_key="test-only", model="glm-5.3", endpoint="https://api.modelarts-maas.com/openai/v1",
            base_url="https://api.modelarts-maas.com/openai/v1",
        )
    with pytest.raises(ValueError, match="configuration invalid"):
        HuaweiMaasClient(api_key="test-only", model=" ")
    with pytest.raises(ValueError, match="positive bounded transport timeouts"):
        HuaweiMaasClient(api_key="test-only", model="glm-5.3", read_seconds=0)

    monkeypatch.setenv("MODEL_API_KEY", "test-only")
    monkeypatch.setenv("MODEL_NAME", " openpangu-2.1-pro ")
    monkeypatch.delenv("MODEL_URL", raising=False)
    monkeypatch.delenv("MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("MAAS_DISABLE_THINKING_KEY", raising=False)
    connector = create_maas_client_from_env()
    assert connector.model == "openpangu-2.1-pro"
    assert connector.connect_seconds == 15
    assert connector.read_seconds == 180
    assert connector.disable_thinking_key == "thinking"
    assert connector.endpoint == "https://api.modelarts-maas.com/openai/v1/chat/completions"
    monkeypatch.setenv("MODEL_NAME", "glm-5.3")
    assert create_maas_client_from_env().disable_thinking_key == "enable_thinking"


@pytest.mark.parametrize("status", [429, 400, 503])
def test_maas_connector_classifies_http_terminal_and_unconfirmed_failures(monkeypatch, status):
    connector = HuaweiMaasClient(api_key="test-only", model="glm-5.3")
    response = FakeStreamingResponse(status_code=status, headers={"Retry-After": "2"})
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post", lambda *_args, **_kwargs: response
    )

    expected = {429: RateLimited, 400: ProviderRejected, 503: UnconfirmedTransportFailure}[status]
    with pytest.raises(expected) as caught:
        connector.chat(**_chat_kwargs())

    if status == 429:
        assert caught.value.retry_after == 2
    elif status == 400:
        assert caught.value.status_code == 400
    else:
        assert str(caught.value) == "nonterminal_http_failure_unconfirmed"
    assert connector.last_transport_summary["http_status"] == status
    assert response.closed is True


@pytest.mark.parametrize(
    ("provider_error", "expected"),
    [
        ({"code": "429", "type": "rate_limit_exceeded", "message": "slow down"}, RateLimited),
        ({"code": "400", "type": "invalid_request", "message": "bad payload"}, ProviderRejected),
        ({"code": "500", "type": "server_error", "message": "upstream"}, UnconfirmedTransportFailure),
    ],
)
def test_maas_connector_classifies_stream_errors_without_visible_content(
    monkeypatch, provider_error, expected
):
    connector = HuaweiMaasClient(api_key="test-only", model="glm-5.3")
    response = FakeStreamingResponse(
        [f"data: {json.dumps({'error': provider_error})}\n\n".encode()]
    )
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post", lambda *_args, **_kwargs: response
    )

    with pytest.raises(expected) as caught:
        connector.chat(**_chat_kwargs())

    if expected is RateLimited:
        assert caught.value.retry_after == 60
    elif expected is ProviderRejected:
        assert caught.value.status_code == 400
    else:
        assert str(caught.value) == "provider_stream_error_unconfirmed"
    assert connector.last_transport_summary["provider_error_code"] == provider_error["code"]
    assert "test-only" not in connector.last_transport_summary["provider_error_message"]
    assert response.closed is True


def test_maas_connector_requires_a_terminal_reason_at_stream_eof(monkeypatch):
    connector = HuaweiMaasClient(api_key="test-only", model="glm-5.3")
    delta = {"choices": [{"index": 0, "delta": {"content": "partial"}, "finish_reason": None}]}
    response = FakeStreamingResponse([f"data: {json.dumps(delta)}\n\n".encode()])
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post", lambda *_args, **_kwargs: response
    )

    with pytest.raises(UnconfirmedTransportFailure, match="missing_terminal_reason_unconfirmed"):
        connector.chat(**_chat_kwargs())
    assert response.closed is True


def test_maas_connector_does_not_deliver_malformed_content_after_terminal_frame(monkeypatch):
    connector = HuaweiMaasClient(api_key="test-only", model="glm-5.3")
    frames = [
        {"choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": "stop"}]},
        {"choices": [{"index": 0, "delta": {"content": 17}, "finish_reason": None}]},
    ]
    response = FakeStreamingResponse(
        [b"".join(f"data: {json.dumps(frame)}\n\n".encode() for frame in frames) + b"data: [DONE]\n\n"]
    )
    monkeypatch.setattr(
        "mathagent.huawei_maas_client.requests.post", lambda *_args, **_kwargs: response
    )

    with pytest.raises(TerminalDeliveryError, match="terminal_delivery_invalid") as caught:
        connector.chat(**_chat_kwargs())
    assert caught.value.reason == "stop"
    assert connector.last_transport_summary["failure_type"] == "ValueError"
    assert response.closed is True
