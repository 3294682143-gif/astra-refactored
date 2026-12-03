"""AgentArts runtime entry for Zygos-Embodied on AgentArts.

POST /invocations {"message": "<task>", "task_family": ..., "seed": ...}
GET  /ping health probe.  The MaaS planner is assembled from MODEL_* env vars;
without credentials the handler reports the missing configuration honestly
instead of fabricating success.  The events sequence carries the full
governance trajectory (M1/R0/cells/repairs/verify/RSI) for Tracing and SSE.
"""
from __future__ import annotations

import os
from typing import Any, Dict

from .embodied_executor import EmbodiedExecutor
from .maas_client import MaasPlanner, PlannerNotConfigured
from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

try:
    from agentarts.sdk import AgentArtsRuntimeApp, RequestContext

    app = AgentArtsRuntimeApp()
except ImportError:  # local dev without agentarts-sdk: executor stays importable
    AgentArtsRuntimeApp = None
    RequestContext = Any
    app = None


def solve_message(message: str, *, task_family: str = "stack_blocks", seed: int = 0,
                  planner=None, service=None, max_cells: int = 24,
                  backend_kind: str | None = None):
    planner = planner or MaasPlanner.from_env()
    if service is None:
        # backend_kind=None -> ASTRA_EMBODIED_BACKEND env -> "cpu" (factory rule).
        service = ZygosEmbodiedMcpService(backend_kind=backend_kind)
    executor = EmbodiedExecutor(service=service, planner=planner, max_cells=max_cells,
                                distill_on_success=True)
    return executor.solve(message, task_family=task_family, seed=seed)


def to_response(result) -> dict:
    return {
        "run_status": result.status,
        "strict_acceptance": "PERFORMED" if result.status == "SOLVED" else "NOT_PERFORMED",
        "open_obligations": result.open_obligations,
        "backend_tier": getattr(result, "backend_tier", None),
        "cells": result.cells,
        "prechecks": result.prechecks,
        "r0_revisions": result.r0_revisions,
        "outcome_unknown": result.outcome_unknown,
        "distill": ({"admitted": result.distill.get("admitted"),
                     "skill_sha256": result.distill.get("skill_sha256")} if result.distill else None),
        "events": result.events,
    }


if app is not None:

    @app.entrypoint
    async def handler(payload: Dict[str, Any], context: RequestContext = None) -> Dict[str, Any]:
        message = (payload or {}).get("message", "")
        if not message:
            return {"response": "请求体中缺少 message 字段", "status": "error"}
        try:
            result = solve_message(
                message,
                task_family=payload.get("task_family", "stack_blocks"),
                seed=int(payload.get("seed", 0)),
                max_cells=int(payload.get("max_cells", 24)),
                backend_kind=payload.get("backend"),
            )
            return {"response": to_response(result), "status": "success"}
        except PlannerNotConfigured as exc:
            return {"response": f"MaaS 未配置: {exc}", "status": "error"}
        except Exception as exc:  # honest error surface, never a fake success
            return {"response": f"执行出错: {exc}", "status": "error"}


if __name__ == "__main__" and app is not None:
    app.run(host="0.0.0.0", port=int(os.getenv("AGENT_RUN_PORT", "8080")))
