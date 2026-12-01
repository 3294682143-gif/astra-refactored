#!/usr/bin/env python
"""MaaS OpenAI 兼容端点连通性自检（蓝图 P0-T3 DoD）。

用法：
    set MODEL_API_KEY=...   # 或 export，永不写入仓库
    set MODEL_URL=https://api.modelarts-maas.com/openai/v1
    set MODEL_NAME=deepseek-v4.1-flash
    python scripts/check_maas_connectivity.py

通过标准：HTTP 200 且响应含合法 finish_reason 与 usage 字段。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    api_key = os.environ.get("MODEL_API_KEY", "").strip()
    base_url = os.environ.get("MODEL_URL", "https://api.modelarts-maas.com/openai/v1").rstrip("/")
    model = os.environ.get("MODEL_NAME", "deepseek-v4.1-flash").strip()
    if not api_key:
        print("SKIP: 未设置 MODEL_API_KEY（连通性检查跳过，不视为通过）")
        return 2
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "ping，请只回复 pong"}],
        "max_tokens": 16,
        "temperature": 0,
    }).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        print(f"FAIL: HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}")
        return 1
    except Exception as exc:  # 网络错误如实报告
        print(f"FAIL: {type(exc).__name__}: {exc}")
        return 1
    choices = payload.get("choices") or []
    finish_reason = choices[0].get("finish_reason") if choices else None
    usage = payload.get("usage")
    if not choices or finish_reason not in {"stop", "length", "tool_calls", "content_filter"}:
        print(f"FAIL: 缺少合法 finish_reason，响应片段: {json.dumps(payload)[:300]}")
        return 1
    if not isinstance(usage, dict) or "total_tokens" not in usage:
        print(f"FAIL: 缺少 usage 统计，响应片段: {json.dumps(payload)[:300]}")
        return 1
    print(f"PASS: model={model} finish_reason={finish_reason} total_tokens={usage['total_tokens']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
