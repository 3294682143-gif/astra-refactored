"""BFF -> official ReasoningAgent adapter.

The adapter maps validated Web budgets to the official public entry point. It
does not route mathematics, read legacy registries, execute tools itself or
invent answers. Tests may inject a scripted public client, but the Node bundle,
Python Host and unified ``use_math_asset`` executor remain the real ones.
"""
from __future__ import annotations

import inspect
import os
from typing import Any, Callable, Mapping, Optional

from .config import DEFAULT_BUDGET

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


def _accepts_budget(factory: Callable[..., Any]) -> bool:
    """Report whether ``factory`` wants the per-run budget mapping."""
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError):  # builtins / C callables: assume zero-arg
        return False
    positional = 0
    for parameter in signature.parameters.values():
        if parameter.kind in (
            parameter.POSITIONAL_ONLY,
            parameter.POSITIONAL_OR_KEYWORD,
            parameter.VAR_POSITIONAL,
        ):
            positional += 1
        elif parameter.kind is parameter.KEYWORD_ONLY and parameter.default is parameter.empty:
            return True
    return positional > 0


class SolverAdapter:
    """Callable solver port used by ``ExecutionManager``."""

    def __init__(
        self,
        *,
        client_factory: Callable[..., Any],
        agent_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._agent_factory = agent_factory
        # A production factory needs the per-run budgets (the transport deadline
        # follows ``problem_seconds``); test fixtures usually need no arguments.
        # Both shapes are accepted explicitly instead of guessing at call time.
        self._factory_takes_budget = _accepts_budget(client_factory)

    def _build_client(self, budgets: Mapping[str, Any]) -> Any:
        if self._factory_takes_budget:
            return self._client_factory(dict(budgets))
        return self._client_factory()

    def _agent_class(self) -> Callable[..., Any]:
        if self._agent_factory is not None:
            return self._agent_factory
        from user_agent import ReasoningAgent

        return ReasoningAgent

    def __call__(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        problem = request.get("problem")
        if not isinstance(problem, str) or not problem.strip():
            raise ValueError("invalid problem")
        budgets = {
            key: request.get(key, DEFAULT_BUDGET[key])
            for key in _BUDGET_KEYS
        }
        client = self._build_client(budgets)
        observer = request.get("_event_sink")
        agent_kwargs = dict(budgets)
        if callable(observer):
            agent_kwargs["observer"] = observer
        if "engine" in request:
            agent_kwargs["engine"] = request["engine"]
        # Embodied routing (Stage 6.3): forward the optional Web run fields so a
        # browser-originated embodied solve reaches ReasoningAgent(domain=...).
        # Absent/None values preserve the original math-only behaviour.
        for key in ("domain", "task_family", "seed"):
            value = request.get(key)
            if value is not None:
                agent_kwargs[key] = value
        resume_checkpoint = request.get("resume_checkpoint")
        if agent_kwargs.get("engine") != "lite":
            mode = (
                request.get("mode")
                or (resume_checkpoint.get("mode") if isinstance(resume_checkpoint, dict) else None)
                or "local"
            )
            agent_kwargs["mode"] = mode
        agent = self._agent_class()(client=client, **agent_kwargs)
        metadata = request.get("metadata")
        if resume_checkpoint is not None:
            result = agent.solve(
                problem,
                dict(metadata) if isinstance(metadata, Mapping) else {},
                resume_checkpoint=resume_checkpoint,
            )
        else:
            result = agent.solve(problem, dict(metadata) if isinstance(metadata, Mapping) else {})
        if not isinstance(result, Mapping):
            raise TypeError("ReasoningAgent.solve must return a mapping")
        payload = dict(result)
        # Export checkpoint from the agent runtime if available so checkpoints persist
        cp = None
        if hasattr(agent, "_impl") and hasattr(agent._impl, "export_checkpoint"):
            try:
                cp = agent._impl.export_checkpoint(problem)
            except Exception:
                cp = None
        if cp is not None and "checkpoint" not in payload:
            payload["checkpoint"] = cp
        # A Web run can never turn a candidate into a verified answer.
        if payload.get("candidate_verified") is not False:
            payload["candidate_verified"] = False
            payload["reason"] = (
                str(payload.get("reason") or "")
                + "; web adapter downgraded candidate_verified to false"
            ).strip("; ")
        payload.setdefault("executed", True)
        payload.setdefault("runId", request.get("run_id"))
        return payload


def build_solver_from_env() -> Optional[SolverAdapter]:
    """Build a production solver only when explicit server credentials exist.

    Credentials are read from the service process environment, never from a
    browser request. Preference:

    1. ``MODEL_API_KEY`` / ``MODEL_URL`` / ``MODEL_NAME`` (Huawei MaaS / AgentArts)
    2. ``ASTRA_S2_*`` / ``INTERN_*`` (legacy 书生)

    With no configuration the BFF keeps the explicit ``SOLVER_NOT_CONFIGURED``
    path rather than silently using a fixture.
    """
    maas_key = (os.environ.get("MODEL_API_KEY") or "").strip()
    maas_model = (os.environ.get("MODEL_NAME") or "").strip()
    maas_url = (
        os.environ.get("MODEL_URL")
        or os.environ.get("MODEL_BASE_URL")
        or "https://api.modelarts-maas.com/openai/v1"
    ).strip()

    legacy_key = os.environ.get("ASTRA_S2_API_KEY") or os.environ.get("INTERN_API_KEY")
    legacy_endpoint = os.environ.get("ASTRA_S2_ENDPOINT") or os.environ.get(
        "INTERN_ENDPOINT"
    )
    legacy_model = os.environ.get("ASTRA_S2_MODEL", "Intern-S2-Preview-397B")

    if not maas_key and not (legacy_key and legacy_endpoint):
        return None

    def _factory(budgets: Mapping[str, Any] | None = None) -> Any:
        """Build one explicit connector for one run, bound via ``PublicChatPort``."""
        from python.astra_bridge.public_chat_port import PublicChatPort

        seconds = (budgets or {}).get(
            "problem_seconds", DEFAULT_BUDGET["problem_seconds"]
        )
        if maas_key and maas_model:
            from mathagent.huawei_maas_client import HuaweiMaasClient

            connector = HuaweiMaasClient(
                api_key=maas_key,
                base_url=maas_url,
                model=maas_model,
                connect_seconds=15,
                read_seconds=180,
            )
        else:
            from mathagent.user_client import UserSuppliedS2Client

            connector = UserSuppliedS2Client(
                api_key=legacy_key,
                endpoint=legacy_endpoint,
                model=legacy_model,
                connect_seconds=15,
                read_seconds=180,
            )
        return PublicChatPort(connector, request_seconds=seconds)

    return SolverAdapter(client_factory=_factory)


__all__ = ["SolverAdapter", "build_solver_from_env"]
