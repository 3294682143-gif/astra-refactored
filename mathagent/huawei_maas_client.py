"""Huawei Cloud MaaS OpenAI-compatible chat connector for Zygos.

Bound to the same ``PublicChatPort`` contract as ``UserSuppliedS2Client``:
``chat(messages, temperature, max_tokens, thinking_mode, stream, timeout,
cancellation)``. The Host / AgentLoop never construct this client themselves.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .runtime.adapter import ProviderRejected, RateLimited, RequestNotDispatched
from .runtime.config import fingerprint
from .runtime.http_observer import exception_types
from .runtime.provider_error import describe_error, rejection_kind
from .runtime.request_observer import observe
from .runtime.response import TerminalDeliveryError, public_choice, terminal_reason
from .runtime.transport import (
    TransportResponse,
    UnconfirmedTransportFailure,
    safe_transport,
)

DEFAULT_BASE_URL = "https://api.modelarts-maas.com/openai/v1"
DEFAULT_CHAT_PATH = "/openai/v1/chat/completions"
ALLOWED_HOST = "api.modelarts-maas.com"


def normalize_chat_endpoint(url: str) -> str:
    """Accept base URL or full ``/chat/completions`` URL; return the chat URL."""
    raw = (url or "").strip().rstrip("/")
    if not raw:
        raise ValueError("endpoint must not be empty")
    if raw.endswith("/chat/completions"):
        return raw
    return raw + "/chat/completions"


def _validate_maas_endpoint(endpoint: str) -> str:
    endpoint = normalize_chat_endpoint(endpoint)
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme != "https"
        or parsed.hostname != ALLOWED_HOST
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path != DEFAULT_CHAT_PATH
        or parsed.port not in {None, 443}
    ):
        raise ValueError(
            "endpoint must be Huawei MaaS HTTPS chat completions "
            f"({ALLOWED_HOST}{DEFAULT_CHAT_PATH})"
        )
    return endpoint


class HuaweiMaasClient:
    """Explicit MaaS connector; never a substitute for an injected platform client."""

    astra_local_coordination_required = True

    def __init__(
        self, *, api_key, endpoint=None, model, base_url=None, connect_seconds=10,
        read_seconds=60, disable_thinking_key=None,
    ):
        if endpoint and base_url:
            raise ValueError("pass endpoint or base_url, not both")
        resolved = endpoint or base_url or DEFAULT_BASE_URL
        self.endpoint = _validate_maas_endpoint(resolved)
        if not api_key or len(api_key) > 4096 or not isinstance(model, str) or not model.strip():
            raise ValueError("explicit MaaS client configuration invalid")
        self._api_key = api_key
        self.model = model.strip()
        thinking_key = disable_thinking_key or (
            "enable_thinking" if self.model == "glm-5.3" else "thinking"
        )
        if thinking_key not in {"thinking", "enable_thinking"}:
            raise ValueError("disable_thinking_key must be thinking or enable_thinking")
        self.disable_thinking_key = thinking_key
        if any(
            type(v) not in {int, float} or not math.isfinite(v) or not 0 < v <= 1200
            for v in (connect_seconds, read_seconds)
        ):
            raise ValueError("positive bounded transport timeouts required")
        self.connect_seconds, self.read_seconds = connect_seconds, read_seconds
        self.last_transport_summary = {}

    def chat(
        self,
        *,
        messages,
        temperature,
        max_tokens,
        thinking_mode=False,
        stream=True,
        timeout=120,
        cancellation=None,
    ):
        if cancellation is None:
            cancellation = threading.Event()
        summary = {
            "stage": "request_validation",
            "attempts": 0,
            "post_dispatch_cancellation_confirmed": False,
        }
        self.last_transport_summary = summary
        if (
            type(max_tokens) is not int
            or not 1 <= max_tokens <= 8192
            or thinking_mode is not False
            or stream is not True
            or temperature != 0.2
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("request violates the frozen public chat settings")
        if cancellation.is_set():
            raise RequestNotDispatched()

        # OpenAI-compatible body: no thinking_mode field. MaaS otherwise
        # enables model-specific hidden reasoning by default; disabling it via
        # the chat template keeps the public port on visible, bounded output.
        # stream_options.include_usage asks the provider for a terminal usage
        # chunk (standard OpenAI streaming extension; it changes NO generation
        # semantics). Without it MaaS returned no usage at all and the token
        # ledger read total_tokens=0 even though calls were billed.
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {self.disable_thinking_key: False},
        }
        response = None
        started = time.monotonic()
        deadline = started + timeout
        summary.update(
            connect_timeout_seconds=min(self.connect_seconds, timeout),
            read_timeout_seconds=min(self.read_seconds, timeout),
            response_headers_seconds=None,
            first_body_chunk_seconds=None,
            response_bytes=0,
        )
        content, usage, finish_reason, done_seen = [], {}, None, False
        total, pending, stream_seen = 0, b"", False

        def consume(chunk):
            nonlocal finish_reason
            if isinstance(chunk, dict) and chunk.get("error"):
                details = describe_error(chunk["error"], self._api_key)
                summary.update(details)
                category = rejection_kind(details, content_seen=any(content))
                observe(
                    "provider_error",
                    **details,
                    category=category or "unknown",
                    content_seen=any(content),
                    at=time.monotonic(),
                )
                if category == "rate_limit":
                    try:
                        retry = float(response.headers.get("Retry-After", "60"))
                    except (TypeError, ValueError):
                        retry = 60
                    retry = max(60, min(21600, retry)) if math.isfinite(retry) else 60
                    summary["retry_after_seconds"] = retry
                    raise RateLimited(retry)
                if category == "invalid_request":
                    code = details.get("provider_error_code", "400")
                    raise ProviderRejected(
                        int(code)
                        if code in {"400", "401", "403", "404", "422"}
                        else 400
                    )
                raise RuntimeError("provider_stream_error_unconfirmed")
            choice = public_choice(chunk)
            if choice is not None:
                reason = terminal_reason(choice)
                if choice.get("finish_reason") == "":
                    summary["empty_finish_reason_chunks"] = (
                        summary.get("empty_finish_reason_chunks", 0) + 1
                    )
                if reason is not None:
                    summary["finish_reason_type"] = type(reason).__name__
                    if isinstance(reason, str) and re.fullmatch(
                        r"[A-Za-z_]{1,32}", reason
                    ):
                        summary["observed_finish_reason"] = reason
                    finish_reason = reason
                    terminal_usage = chunk.get("usage")
                    receipt_usage = dict(usage)
                    if isinstance(terminal_usage, dict):
                        receipt_usage.update(
                            {
                                key: terminal_usage[key]
                                for key in (
                                    "prompt_tokens",
                                    "completion_tokens",
                                    "total_tokens",
                                )
                                if type(terminal_usage.get(key)) is int
                                and terminal_usage[key] >= 0
                            }
                        )
                    observe(
                        "terminal_receipt",
                        finish_reason=reason,
                        usage=receipt_usage,
                        at=time.monotonic(),
                    )
                text = (choice.get("delta") or choice.get("message") or {}).get(
                    "content"
                )
                if text is not None:
                    if not isinstance(text, str):
                        raise ValueError("invalid public content type")
                    content.append(text)
                    observe("visible_content", content=text, at=time.monotonic())
            raw_usage = chunk.get("usage") or {}
            usage.update(
                {
                    k: raw_usage[k]
                    for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                    if type(raw_usage.get(k)) is int and raw_usage[k] >= 0
                }
            )

        def consume_line(line):
            nonlocal done_seen, stream_seen
            line = line.strip()
            if not line or line.startswith((b":", b"event:", b"id:", b"retry:")):
                return
            if line.startswith(b"data:"):
                stream_seen = True
                body = line[5:].strip()
                if body == b"[DONE]":
                    done_seen = True
                else:
                    consume(json.loads(body.decode("utf-8")))
            else:
                consume(json.loads(line.decode("utf-8")))

        try:
            observe(
                "http_dispatch",
                payload=payload,
                payload_sha256=fingerprint(payload),
                absolute_deadline=deadline,
                at=started,
                connect_seconds=min(self.connect_seconds, timeout),
                stream_idle_read_seconds=min(self.read_seconds, timeout),
            )
            summary.update(stage="http_dispatch", attempts=1)
            observe("transport_snapshot", transport=safe_transport(summary), at=started)
            response = requests.post(
                self.endpoint,
                headers={
                    "Authorization": "Bearer " + self._api_key,
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=(
                    min(self.connect_seconds, timeout),
                    min(self.read_seconds, timeout),
                ),
                allow_redirects=False,
                stream=True,
            )
            status = response.status_code
            summary["response_headers_seconds"] = max(0, time.monotonic() - started)
            observe("http_headers", http_status=status, at=time.monotonic())
            summary.update(
                {
                    "stage": "http_response",
                    "http_status": status,
                    "attempts": 1,
                    "post_dispatch_cancellation_confirmed": False,
                }
            )
            observe(
                "transport_snapshot",
                transport=safe_transport(summary),
                at=time.monotonic(),
            )
            if status == 429:
                try:
                    delay = float(response.headers.get("Retry-After", "60"))
                except ValueError:
                    delay = 60
                raise RateLimited(
                    max(0, min(21600, delay)) if math.isfinite(delay) else 60
                )
            if 400 <= status < 500 and status != 408:
                raise ProviderRejected(status)
            if status != 200:
                raise RuntimeError("nonterminal_http_failure_unconfirmed")
            summary["stage"] = "public_content_decode"
            for block in response.iter_content(chunk_size=4096):
                if block and summary["first_body_chunk_seconds"] is None:
                    summary["first_body_chunk_seconds"] = max(
                        0, time.monotonic() - started
                    )
                total += len(block)
                summary["response_bytes"] = total
                if total > 2 * 1024 * 1024:
                    raise RuntimeError("response_resource_limit_unconfirmed")
                pending += block
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if len(line) > 65536:
                        raise RuntimeError("response_line_limit_unconfirmed")
                    consume_line(line)
                    if done_seen:
                        break
                if len(pending) > 65536:
                    raise RuntimeError("response_line_limit_unconfirmed")
                # Providers may send a usage-only chunk after finish_reason and
                # before [DONE]. Only [DONE] or transport EOF ends the read.
                if done_seen:
                    break
                if cancellation.is_set() or time.monotonic() >= deadline:
                    raise RuntimeError("post_dispatch_cancellation_unconfirmed")
            if pending.strip():
                consume_line(pending)
            if finish_reason is None:
                raise RuntimeError("missing_terminal_reason_unconfirmed")
            result = "".join(content)
            if len(result.encode("utf-8")) > 65536:
                raise RuntimeError("content_limit_unconfirmed")
            summary.update(
                stage="terminal_response",
                transport="SSE" if stream_seen else "JSON",
                done_seen=done_seen,
                finish_reason=finish_reason,
            )
            return TransportResponse(
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {"content": result},
                            "finish_reason": finish_reason,
                        }
                    ],
                    "usage": usage,
                },
                summary,
            )
        except Exception as exc:
            summary["exception_types"] = exception_types(exc)
            summary["failure_type"] = type(exc).__name__
            if finish_reason is not None:
                observe(
                    "transport_failure",
                    transport=safe_transport(summary),
                    at=time.monotonic(),
                )
                raise TerminalDeliveryError(finish_reason, summary) from None
            if isinstance(exc, (ProviderRejected, RateLimited, RequestNotDispatched)):
                exc.transport = summary
                raise
            safe_codes = {
                "missing_terminal_reason_unconfirmed",
                "post_dispatch_cancellation_unconfirmed",
                "response_resource_limit_unconfirmed",
                "response_line_limit_unconfirmed",
                "nonterminal_http_failure_unconfirmed",
                "provider_stream_error_unconfirmed",
            }
            code = (
                str(exc) if str(exc) in safe_codes else "transport_failure_unconfirmed"
            )
            summary["failure_code"] = code
            observe(
                "transport_failure",
                transport=safe_transport(summary),
                at=time.monotonic(),
            )
            error_type = (
                "RuntimeError"
                if isinstance(exc, requests.RequestException)
                else type(exc).__name__
            )
            raise UnconfirmedTransportFailure(error_type, summary, code) from None
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception as exc:  # noqa: BLE001
                    summary["cleanup_error_type"] = type(exc).__name__


def create_maas_client_from_env(
    *, connect_seconds: float = 15, read_seconds: float = 180,
    disable_thinking_key: str | None = None,
) -> HuaweiMaasClient:
    """Build a MaaS client from ``MODEL_*`` (AgentArts runtime env convention)."""
    api_key = (os.environ.get("MODEL_API_KEY") or "").strip()
    model = (os.environ.get("MODEL_NAME") or "").strip()
    base_url = (
        os.environ.get("MODEL_URL") or os.environ.get("MODEL_BASE_URL") or DEFAULT_BASE_URL
    ).strip()
    thinking_key = disable_thinking_key or os.environ.get(
        "MAAS_DISABLE_THINKING_KEY", ""
    ).strip() or None
    if not api_key or not model:
        raise ValueError("MODEL_API_KEY and MODEL_NAME are required")
    return HuaweiMaasClient(
        api_key=api_key,
        base_url=base_url,
        model=model,
        connect_seconds=connect_seconds,
        read_seconds=read_seconds,
        disable_thinking_key=thinking_key,
    )


def write_maas_user_client_conf(
    path: os.PathLike[str] | str,
    *,
    api_key: str,
    model: str,
    base_url: str = DEFAULT_BASE_URL,
) -> Path:
    """Write the dumb key=value file both create_client factories understand."""
    target = Path(path)
    endpoint = normalize_chat_endpoint(base_url)
    body = (
        f"endpoint={endpoint}\n"
        f"model={model.strip()}\n"
        f"credential={api_key.strip()}\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


__all__ = [
    "ALLOWED_HOST",
    "DEFAULT_BASE_URL",
    "DEFAULT_CHAT_PATH",
    "HuaweiMaasClient",
    "create_maas_client_from_env",
    "normalize_chat_endpoint",
    "write_maas_user_client_conf",
]
