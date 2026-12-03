# app.py
"""AgentArts HTTP entry — Zygos / Astra formal TS runtime flow.

Aligned with「使用说明」final submission profile:
  engine=\"ts\" (Python Host → Node AgentLoop M1–M5)
  full-arch budgets via ASTRA_MAX_* / ASTRA_PROBLEM_SECONDS
  honesty: candidate_verified=false, strictAcceptance=NOT_PERFORMED

Payload: {\"message\": \"<math problem>\"} plus optional engine/budget overrides.
"""

from __future__ import annotations

import asyncio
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
from user_agent import ReasoningAgent  # noqa: E402

app = AgentArtsRuntimeApp()

# Full-architecture profile from 使用说明 §5（评估推荐配置）
_FULL_ARCH_PROFILE: dict[str, Any] = {
    "max_model_calls": 200,
    "max_work_units": 64,
    "max_effects": 2,
    "max_reviews": 2,
    "max_method_loads": 2,
    "max_repairs": 3,
    "max_consensus": 8,
    "max_r0": 1,
    "problem_seconds": 1200.0,
    "policy": "BEST_EFFORT",
}

# AgentArts sync HTTP often dies around a few minutes (524). Default to a
# still-formal Host+Node profile that finishes simple problems under ~2 min.
# Set ASTRA_PROFILE=full to restore the 使用说明 full-arch budgets.
_CLOUD_SAFE_TS_PROFILE: dict[str, Any] = {
    "max_model_calls": 48,
    "max_work_units": 12,
    "max_effects": 2,
    "max_reviews": 1,
    "max_method_loads": 2,
    "max_repairs": 1,
    "max_consensus": 2,
    "max_r0": 0,
    "problem_seconds": 600.0,
    "policy": "BEST_EFFORT",
}

_ENV_BUDGET_MAP = {
    "max_model_calls": "ASTRA_MAX_MODEL_CALLS",
    "max_work_units": "ASTRA_MAX_WORK_UNITS",
    "max_effects": "ASTRA_MAX_EFFECTS",
    "max_reviews": "ASTRA_MAX_REVIEWS",
    "max_method_loads": "ASTRA_MAX_METHOD_LOADS",
    "max_repairs": "ASTRA_MAX_REPAIRS",
    "max_consensus": "ASTRA_MAX_CONSENSUS",
    "max_r0": "ASTRA_MAX_R0",
    "problem_seconds": "ASTRA_PROBLEM_SECONDS",
}

_TS_INT_KEYS = (
    "max_model_calls",
    "max_work_units",
    "max_effects",
    "max_reviews",
    "max_method_loads",
    "max_repairs",
    "max_consensus",
    "max_r0",
)


def _problem_from_payload(payload: Mapping[str, Any]) -> str:
    for key in ("message", "problem", "query", "input"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _engine_from_payload(payload: Mapping[str, Any]) -> str:
    # Formal default is ts; payload/env may opt into lite/legacy.
    req = payload.get("engine")
    if isinstance(req, str) and req.strip().lower() in {"lite", "ts", "legacy"}:
        return req.strip().lower()
    env_engine = (os.environ.get("ASTRA_SOLVER_ENGINE") or "").strip().lower()
    if env_engine in {"lite", "ts", "legacy"}:
        return env_engine
    return "ts"


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value != value or value <= 0:
        return default
    return value


def _active_base_profile() -> dict[str, Any]:
    profile = (os.environ.get("ASTRA_PROFILE") or "cloud").strip().lower()
    if profile in {"full", "full-arch", "evaluation", "eval"}:
        return dict(_FULL_ARCH_PROFILE)
    return dict(_CLOUD_SAFE_TS_PROFILE)


def _profile_defaults() -> dict[str, Any]:
    """Merge base profile with optional ASTRA_* env overrides."""
    base = _active_base_profile()
    for key, env_name in _ENV_BUDGET_MAP.items():
        if key == "problem_seconds":
            base[key] = _env_float(env_name, float(base[key]))
        else:
            base[key] = _env_int(env_name, int(base[key]))
    policy = (os.environ.get("ASTRA_POLICY") or "").strip()
    if policy:
        base["policy"] = policy
    return base


def _bounded_seconds(raw: Any, default: float) -> float:
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = default
    if seconds != seconds or seconds <= 0:
        seconds = default
    return min(max(seconds, 0.1), 1200.0)


def _ts_min_problem_seconds() -> float:
    """Floor for formal TS. Too-short budgets end as OUTCOME_UNKNOWN → Unsolved."""
    default_floor = 180.0
    if (os.environ.get("ASTRA_PROFILE") or "cloud").strip().lower() in {
        "full",
        "full-arch",
        "evaluation",
        "eval",
    }:
        default_floor = 600.0
    return min(max(_env_float("ASTRA_TS_MIN_PROBLEM_SECONDS", default_floor), 60.0), 1200.0)


def _agent_kwargs(payload: Mapping[str, Any], engine: str) -> dict[str, Any]:
    defaults = _profile_defaults()
    seconds = _bounded_seconds(
        payload.get("problem_seconds", defaults["problem_seconds"]),
        float(defaults["problem_seconds"]),
    )

    if engine == "lite":
        # lite only accepts PlatformPolicy objects or None — never a bare string.
        kwargs = {
            "engine": "lite",
            "problem_seconds": seconds,
            "max_steps": int(payload.get("max_steps", 8)),
        }
        for key in ("max_methods", "max_method_chars"):
            if key in payload:
                kwargs[key] = payload[key]
        return kwargs

    # Formal TS needs enough wall time for Host↔Node↔MaaS (R0/WORK/reviews).
    # Sub-floor budgets previously latched OUTCOME_UNKNOWN and returned Unsolved.
    seconds = max(seconds, _ts_min_problem_seconds())

    # Formal TS path: Host + AgentLoop (M1–M5 / 共识 / R2 / REPAIR / R4 / 闭合)
    kwargs = {
        "engine": engine,
        "mode": payload.get("mode") or "local",
        "policy": payload.get("policy", defaults["policy"]),
        "problem_seconds": seconds,
    }
    for key in _TS_INT_KEYS:
        raw = payload.get(key, defaults[key])
        try:
            kwargs[key] = int(raw)
        except (TypeError, ValueError):
            kwargs[key] = int(defaults[key])
    return kwargs


def _pick_answer(result: Mapping[str, Any]) -> Any:
    for key in (
        "final_response",
        "answer",
        "final_answer",
        "candidate",
        "response",
    ):
        if key in result and result[key] is not None:
            value = result[key]
            # Surface a short diagnostic when formal TS ends without a candidate.
            if (
                isinstance(value, str)
                and value.strip() == "Unsolved."
                and result.get("status") == "unsolved"
            ):
                code = result.get("code") or result.get("stopReason") or "NO_CANDIDATE"
                stage = result.get("stage")
                if stage:
                    return f"Unsolved. ({code} @ {stage})"
                return f"Unsolved. ({code})"
            return value
    return result


def _enforce_honesty(payload_out: dict[str, Any]) -> dict[str, Any]:
    """Keep submission red lines; never upgrade verification claims."""
    if payload_out.get("candidate_verified") is not False:
        payload_out["candidate_verified"] = False
        payload_out["reason"] = (
            str(payload_out.get("reason") or "")
            + "; agentarts adapter downgraded candidate_verified to false"
        ).strip("; ")
    if "strictAcceptance" in payload_out and payload_out.get("strictAcceptance") not in {
        None,
        "NOT_PERFORMED",
    }:
        payload_out["strictAcceptance"] = "NOT_PERFORMED"
        payload_out["reason"] = (
            str(payload_out.get("reason") or "")
            + "; agentarts adapter forced strictAcceptance=NOT_PERFORMED"
        ).strip("; ")
    elif "strictAcceptance" not in payload_out:
        payload_out["strictAcceptance"] = "NOT_PERFORMED"
    return payload_out


def _is_embodied_payload(payload: Mapping[str, Any]) -> bool:
    """具身域路由判定：显式 domain=embodied 或携带 task_family 字段。"""
    return payload.get("domain") == "embodied" or "task_family" in payload


def _solve_embodied(payload: Mapping[str, Any], problem: str, *, planner=None) -> dict[str, Any]:
    """具身任务经 Python Host + v1.5 manifest + Node AgentHostFlow 的正式链路。

    生产路径（planner=None）：ReasoningAgent(engine="ts", domain="embodied") →
    AgentRuntime → Python Host（v1.5 manifest）→ Node AgentHostFlow（域路由）。
    离线测试路径（planner 注入）：具身执行器用 fake planner 驱动（已验证）。
    """
    if planner is not None:
        from python.astra_agentarts.embodied_executor import EmbodiedExecutor

        executor = EmbodiedExecutor(
            planner=planner,
            max_cells=int(payload.get("max_cells", 24)),
            distill_on_success=True,
            rsi_reuse=bool(payload.get("rsi_reuse", True)),
        )
        result = executor.solve(
            problem,
            task_family=str(payload.get("task_family", "stack_blocks")),
            seed=int(payload.get("seed", 0)),
        )
        response = {
            "run_status": result.status,
            "open_obligations": result.open_obligations,
            "cells": result.cells,
            "prechecks": result.prechecks,
            "r0_revisions": result.r0_revisions,
            "outcome_unknown": result.outcome_unknown,
            "rsi_reused": result.rsi_reused,
            "events": result.events,
            "candidate_verified": False,
            "strictAcceptance": "PERFORMED" if result.status == "SOLVED" else "NOT_PERFORMED",
        }
        return {"response": response, "status": "success"}

    from mathagent.huawei_maas_client import create_maas_client_from_env
    from python.astra_bridge.public_chat_port import PublicChatPort

    seconds = float(payload.get("problem_seconds", 600))
    try:
        connector = create_maas_client_from_env(connect_seconds=15, read_seconds=180)
        client = PublicChatPort(connector, request_seconds=seconds)
        agent = ReasoningAgent(
            client=client,
            engine="ts",
            domain="embodied",
            problem_seconds=seconds,
            max_model_calls=int(payload.get("max_model_calls", 48)),
            max_r0=int(payload.get("max_r0", 2)),
            max_cells=int(payload.get("max_cells", 24)),
            max_prechecks=int(payload.get("max_prechecks", 32)),
            task_family=str(payload.get("task_family", "stack_blocks")),
            seed=int(payload.get("seed", 0)),
        )
        result = agent.solve(problem, payload.get("metadata"))
    except Exception as exc:
        return {"response": f"具身执行失败: {exc}", "status": "error"}
    embodied = result.get("embodiedResult") if isinstance(result.get("embodiedResult"), dict) else result
    run_status = embodied.get("runStatus", "WITHHELD")
    response = {
        "run_status": run_status,
        "open_obligations": embodied.get("openObligations", []),
        "cells": embodied.get("cells", 0),
        "prechecks": embodied.get("prechecks", 0),
        "r0_revisions": embodied.get("r0Revisions", 0),
        "outcome_unknown": embodied.get("outcomeUnknown", False),
        "events": result.get("events", []),
        "candidate_verified": False,
        "strictAcceptance": "PERFORMED" if run_status == "SOLVED" else "NOT_PERFORMED",
    }
    return {"response": response, "status": "success"}


def solve_problem(payload: Mapping[str, Any]) -> dict[str, Any]:
    problem = _problem_from_payload(payload)
    if not problem:
        return {"response": "请求体中缺少 message/problem 字段", "status": "error"}

    # 唯一正式入口的域路由：具身请求进入具身执行器，数学问题走原 TS 链路。
    if _is_embodied_payload(payload):
        return _solve_embodied(payload, problem)

    engine = _engine_from_payload(payload)
    agent_kwargs = _agent_kwargs(payload, engine)
    request_seconds = float(agent_kwargs["problem_seconds"])

    # Prefer release bundle unless operator sets ASTRA_STDIO_RUNTIME=dev.
    # (dev needs workspace dist + node_modules; image ships release bundle.)

    connector = create_maas_client_from_env(connect_seconds=15, read_seconds=180)
    client = PublicChatPort(connector, request_seconds=request_seconds)

    agent = ReasoningAgent(client=client, **agent_kwargs)
    metadata = payload.get("metadata")
    # Do not forward answer/gold labels into the model path.
    clean_meta: dict[str, Any] = {}
    if isinstance(metadata, Mapping):
        for key, value in metadata.items():
            if str(key).lower() in {"answer", "gold", "label", "reference"}:
                continue
            clean_meta[key] = value

    result = agent.solve(problem, clean_meta)
    if not isinstance(result, Mapping):
        raise TypeError("ReasoningAgent.solve must return a mapping")

    payload_out = _enforce_honesty(dict(result))
    return {
        "response": _pick_answer(payload_out),
        "status": "success" if payload_out.get("status") != "error" else "error",
        "result": payload_out,
        "engine": engine,
        "candidate_verified": False,
        "strictAcceptance": payload_out.get("strictAcceptance", "NOT_PERFORMED"),
        "stopReason": payload_out.get("stopReason"),
        "profile": {
            "max_model_calls": agent_kwargs.get("max_model_calls"),
            "max_work_units": agent_kwargs.get("max_work_units"),
            "max_effects": agent_kwargs.get("max_effects"),
            "max_reviews": agent_kwargs.get("max_reviews"),
            "max_method_loads": agent_kwargs.get("max_method_loads"),
            "max_repairs": agent_kwargs.get("max_repairs"),
            "max_consensus": agent_kwargs.get("max_consensus"),
            "max_r0": agent_kwargs.get("max_r0"),
            "problem_seconds": agent_kwargs.get("problem_seconds"),
        },
    }


@app.entrypoint
async def handler(
    payload: Dict[str, Any], context: Optional[RequestContext] = None
) -> Dict[str, Any]:
    # Run solve off the event loop so long TS Host/Node work does not freeze
    # uvicorn (AgentArts sandbox health checks otherwise see a wedged process).
    try:
        return await asyncio.to_thread(solve_problem, payload or {})
    except Exception as exc:  # noqa: BLE001 - surface honestly to the gateway
        return {
            "response": f"执行出错: {exc}",
            "status": "error",
            "candidate_verified": False,
            "strictAcceptance": "NOT_PERFORMED",
        }


if __name__ == "__main__":
    port = int(os.getenv("AGENT_RUN_PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
