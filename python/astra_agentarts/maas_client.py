"""MaaS multimodal planner adapter for the embodied executor (R-1).

Only the trusted Host holds credentials and performs model calls.  This module
adds the embodied planning surface on top of mathagent.huawei_maas_client
(frozen public chat settings): role/prompt/context -> text, plus content-
addressed imageRef -> OpenAI-compatible image_url assembly for VLM review.
Images never travel inside JSON-RPC frames; they are resolved from the Host's
content store with SHA-256 verification.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path


class PlannerNotConfigured(RuntimeError):
    """Raised when a real MaaS call is attempted without MODEL_* env config."""


class _Cancellation:
    def __init__(self):
        self._flag = False

    def is_set(self) -> bool:
        return self._flag

    def set(self) -> None:
        self._flag = True


@dataclass(frozen=True)
class PlannerUsage:
    total_tokens: int = 0
    finish_reason: str = ""


def resolve_image_ref(ref: dict, images_root: str | Path) -> Path:
    """Resolve a content-addressed frame reference to a verified local file.

    The frame id is sanitized to a bare filename; the file's SHA-256 must match
    the reference, so a swapped or corrupted frame fails loudly.
    """
    root = Path(images_root).resolve()
    raw_id = str(ref.get("frameId", ""))
    frame_id = Path(raw_id).name
    # Refuse path-bearing ids explicitly instead of silently sanitizing them:
    # an escaping reference must be visible in the audit, never rewritten.
    if not raw_id or frame_id != raw_id or raw_id in {".", ".."}:
        raise PermissionError("imageRef frameId must be a bare filename without path segments")
    target = (root / f"{frame_id}.png").resolve()
    if root not in target.parents:
        raise PermissionError("imageRef escapes the content store")
    expected = ref.get("sha256")
    if expected:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != expected:
            raise ValueError(f"frame {frame_id} sha256 mismatch")
    return target


def assemble_multimodal_messages(
    prompt: str,
    context: dict,
    image_refs=(),
    *,
    images_root: str | Path | None = None,
    image_max_side: int = 640,
) -> list[dict]:
    """Build OpenAI-compatible messages with on-demand image_url blocks."""
    messages = [{"role": "system", "content": prompt}]
    blocks: list[dict] = [{"type": "text", "text": json.dumps(context, ensure_ascii=False)}]
    for ref in image_refs:
        if images_root is None:
            raise ValueError("image_refs require images_root")
        path = resolve_image_ref(ref, images_root)
        data = path.read_bytes()
        if image_max_side and image_max_side > 0:
            data = _downscale_png(data, image_max_side)
        encoded = base64.b64encode(data).decode("ascii")
        blocks.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
    messages.append({"role": "user", "content": blocks})
    return messages


def _downscale_png(data: bytes, max_side: int) -> bytes:
    import io
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        scale = max_side / max(width, height)
        if scale >= 1.0:
            return data
        resized = image.resize((max(1, int(width * scale)), max(1, int(height * scale))))
        buffer = io.BytesIO()
        resized.save(buffer, format="PNG")
        return buffer.getvalue()


def extract_chat_text(payload) -> str:
    """Tolerantly extract assistant text from an OpenAI-compatible response."""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("content"), str):
            return payload["content"]
        choices = payload.get("choices") or []
        if choices:
            message = choices[0].get("message") or {}
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "".join(block.get("text", "") for block in content if isinstance(block, dict))
        if isinstance(payload.get("text"), str):
            return payload["text"]
    return str(payload)


class MaasPlanner:
    """Planner protocol for the embodied executor, backed by HuaweiMaasClient."""

    def __init__(self, client=None):
        self.client = client
        self.calls = 0
        self.total_tokens = 0
        self.call_log: list[dict] = []

    @classmethod
    def from_env(cls):
        from mathagent.huawei_maas_client import create_maas_client_from_env

        return cls(create_maas_client_from_env())

    def generate(self, *, role: str, prompt: str, context: dict, image_refs=()) -> str:
        if self.client is None:
            raise PlannerNotConfigured("MODEL_API_KEY / MODEL_NAME are required for live planning")
        messages = [{"role": "system", "content": prompt},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)}]
        if image_refs:
            root = context.get("images_root")
            messages = assemble_multimodal_messages(prompt, context, image_refs, images_root=root)
        # deepseek-v4.1-flash spends reasoning tokens before visible output:
        # 2048 was exhausted by reasoning on long prompts (empty content with
        # finish_reason="length").  The same happens to R0 reviewers at 4096 when
        # they audit a ~1800-char plan: reasoning starves the verdict line, and an
        # empty review is safely judged ISSUES.  Give EVERY role 8192 of headroom.
        # The shared HuaweiMaasClient FREEZES max_tokens to 1..8192 (public chat
        # settings) — a larger budget is rejected, never silently rewritten.
        # 2026-12-03 live evidence: at 8192 a full R0 round could still starve
        # (finish=length/chars=0 three times in a row; 16 of 26 calls empty).
        # Mitigation stays inside the frozen contract: retries explicitly ask
        # the model to shorten its reasoning instead of re-running the same call.
        max_out = max(1, min(8192, int(os.environ.get("MAAS_MAX_OUTPUT_TOKENS", "8192"))))
        text = ""
        # Reasoning-token exhaustion is intermittent: a call can return EMPTY
        # content with finish_reason="length" even at large budgets.  An empty
        # reply means "the review/generation did not finish", NOT "unsafe" —
        # retry with a brevity hint instead of misreading starvation as danger.
        for attempt in range(3):
            attempt_messages = messages
            if attempt:
                hint = "\nKeep your internal reasoning brief and output the final answer directly."
                attempt_messages = [dict(messages[0], content=messages[0]["content"] + hint)] + messages[1:]
            try:
                payload = self.client.chat(
                    messages=attempt_messages, temperature=0.2, max_tokens=max_out, thinking_mode=False,
                    stream=True, timeout=120.0, cancellation=_Cancellation(),
                )
            except Exception as exc:
                # MaaS 429 (RateLimited: <seconds>) is transient back-pressure, not
                # an episode failure: wait the advertised backoff and retry within
                # the same bounded attempt budget instead of crashing the run.
                if exc.__class__.__name__ == "RateLimited":
                    wait = 60.0
                    if exc.args:
                        try:
                            wait = float(exc.args[0])
                        except (TypeError, ValueError):
                            pass
                    self.call_log.append({"role": role, "attempt": attempt,
                                          "finish_reason": "rate_limited",
                                          "reply_chars": 0, "reply_head": ""})
                    time.sleep(max(1.0, min(wait + 1.0, 65.0)))
                    continue
                raise
            self.calls += 1
            if isinstance(payload, dict):
                usage = payload.get("usage") or {}
                self.total_tokens += int(usage.get("total_tokens", 0) or 0)
            text = extract_chat_text(payload)
            finish = ""
            if isinstance(payload, dict):
                choices = payload.get("choices") or []
                if choices:
                    finish = str(choices[0].get("finish_reason", ""))
            self.call_log.append({"role": role, "attempt": attempt, "finish_reason": finish,
                                  "reply_chars": len(text), "reply_head": text[:400]})
            if text.strip():
                return text
        return text


__all__ = [
    "MaasPlanner",
    "PlannerNotConfigured",
    "assemble_multimodal_messages",
    "extract_chat_text",
    "resolve_image_ref",
]
