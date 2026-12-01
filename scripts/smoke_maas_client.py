#!/usr/bin/env python3
"""Smoke-test HuaweiMaasClient against live MaaS (requires MODEL_* in env/.env)."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from mathagent.huawei_maas_client import create_maas_client_from_env


def main() -> int:
    client = create_maas_client_from_env(connect_seconds=15, read_seconds=60)
    cancellation = threading.Event()
    response = client.chat(
        messages=[
            {"role": "system", "content": "用一句话回答。"},
            {"role": "user", "content": "1+1等于几？只输出数字。"},
        ],
        temperature=0.2,
        max_tokens=64,
        thinking_mode=False,
        stream=True,
        timeout=60.0,
        cancellation=cancellation,
    )
    text = response["choices"][0]["message"]["content"]
    print("model=", client.model)
    print("endpoint=", client.endpoint)
    print("content=", text)
    print("finish=", response["choices"][0]["finish_reason"])
    print("usage=", response.get("usage"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print("SMOKE_FAILED:", type(exc).__name__, exc, file=sys.stderr)
        raise SystemExit(1)
