#!/usr/bin/env python3
"""End-to-end smoke: HuaweiMaasClient + PublicChatPort + ReasoningAgent(engine=lite)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from mathagent.huawei_maas_client import create_maas_client_from_env
from python.astra_bridge.public_chat_port import PublicChatPort
from user_agent import ReasoningAgent


def main() -> int:
    connector = create_maas_client_from_env(connect_seconds=15, read_seconds=120)
    client = PublicChatPort(connector, request_seconds=120.0)
    agent = ReasoningAgent(
        client=client,
        engine="lite",
        problem_seconds=120.0,
        max_steps=8,
    )
    result = agent.solve("Compute 17*19. Only give the integer answer.")
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str)[:4000])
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
