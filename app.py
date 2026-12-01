# app.py
"""AgentArts HTTP entry for Zygos / Astra (math core preserved).

Payload: ``{"message": "<math problem>"}`` (optional budgets / engine).
Returns a JSON object with the ReasoningAgent solve payload plus status.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

load_dotenv(_ROOT / ".env")

from agentarts.sdk import AgentArtsRuntimeApp, RequestContext  # noqa: E402

from mathagent.huawei_maas_client import create_maas_client_from_env  # noqa: E402
from python.astra_bridge.public_chat_port import PublicChatPort  # noqa: E402
from python.astra_web.config import DEFAULT_BUDGET  # noqa: E402
from user_agent import ReasoningAgent  # noqa: E402

app = AgentArtsRuntimeApp()

_BUDGET_KEYS = (
    "max_model_calls",
    "max_work_units",
    "max_effects",
    "max_reviews",
    "max_method_loads",
    "max_repairs",
    "max_consensus",
    "max_r0",
    "problem_seconds",
    "policy",
)


def _problem_from_payload(payload: Mapping[str, Any]) -> str:
    for key in ("message", "problem", "query", "input"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _budgets_from_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    budgets = {key: payload.get(key, DEFAULT_BUDGET[key]) for key in _BUDGET_KEYS}
    raw = budgets.get("problem_seconds")
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = float(DEFAULT_BUDGET["problem_seconds"])
    budgets["problem_seconds"] = min(max(seconds, 0.1), 1200.0)
    return budgets


def _engine_from_payload(payload: Mapping[str, Any]) -> str:
    env_engine = (os.environ.get("ASTRA_SOLVER_ENGINE") or "").strip().lower()
    if env_engine in {"lite", "ts", "legacy"}:
        return env_engine
    req = payload.get("engine")
    if isinstance(req, str) and req.strip().lower() in {"lite", "ts", "legacy"}:
        return req.strip().lower()
    return "ts"


def solve_problem(payload: Mapping[str, Any]) -> dict[str, Any]:
    problem = _problem_from_payload(payload)
    if not problem:
        return {"response": "请求体中缺少 message/problem 字段", "status": "error"}

    budgets = _budgets_from_payload(payload)
    engine = _engine_from_payload(payload)
    # Prefer packaged release bundle unless operator explicitly set ASTRA_STDIO_RUNTIME.

    connector = create_maas_client_from_env(connect_seconds=15, read_seconds=180)
    client = PublicChatPort(connector, request_seconds=budgets["problem_seconds"])
    agent_kwargs = dict(budgets)
    agent_kwargs["engine"] = engine
    if engine != "lite":
        agent_kwargs["mode"] = payload.get("mode") or "local"

    agent = ReasoningAgent(client=client, **agent_kwargs)
    metadata = payload.get("metadata")
    result = agent.solve(
        problem,
        dict(metadata) if isinstance(metadata, Mapping) else {},
    )
    if not isinstance(result, Mapping):
        raise TypeError("ReasoningAgent.solve must return a mapping")

    payload_out = dict(result)
    # Honesty red line: web/cloud entry never upgrades verification.
    if payload_out.get("candidate_verified") is not False:
        payload_out["candidate_verified"] = False
        payload_out["reason"] = (
            str(payload_out.get("reason") or "")
            + "; agentarts adapter downgraded candidate_verified to false"
        ).strip("; ")

    answer = (
        payload_out.get("answer")
        or payload_out.get("final_answer")
        or payload_out.get("candidate")
        or payload_out.get("response")
    )
    return {
        "response": answer if answer is not None else payload_out,
        "status": "success",
        "result": payload_out,
        "engine": engine,
        "candidate_verified": False,
    }


@app.entrypoint
async def handler(
    payload: Dict[str, Any], context: Optional[RequestContext] = None
) -> Dict[str, Any]:
    try:
        return solve_problem(payload or {})
    except Exception as exc:  # noqa: BLE001 - surface honestly to the gateway
        return {"response": f"执行出错: {exc}", "status": "error"}


if __name__ == "__main__":
    port = int(os.getenv("AGENT_RUN_PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
