#!/usr/bin/env python3
"""End-to-end smoke: HuaweiMaasClient + PublicChatPort + ReasoningAgent(engine=ts)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

# Prefer the self-contained release bundle (no workspace node_modules required).
os.environ.pop("ASTRA_STDIO_RUNTIME", None)

from mathagent.huawei_maas_client import create_maas_client_from_env
from python.astra_bridge.public_chat_port import PublicChatPort
from user_agent import ReasoningAgent


def main() -> int:
    connector = create_maas_client_from_env(connect_seconds=15, read_seconds=180)
    client = PublicChatPort(connector, request_seconds=180.0)
    agent = ReasoningAgent(
        client=client,
        engine="ts",
        mode="local",
        problem_seconds=180.0,
        max_model_calls=8,
        max_r0=1,
        max_consensus=1,
        max_effects=2,
        max_reviews=1,
        max_repairs=1,
    )
    result = agent.solve("Compute 17*19. Only give the integer answer.")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str)[:5000])
    if result.get("candidate_verified") is not False:
        print("RED_LINE_BROKEN: candidate_verified must be false", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print("SMOKE_FAILED:", type(exc).__name__, exc, file=sys.stderr)
        raise SystemExit(1)
