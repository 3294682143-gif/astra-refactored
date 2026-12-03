"""Trusted Host bridge for embodied.* RPC (protocol 1.5-embodied-agentarts).

R-1: the Python Host exclusively owns model calls, budgets and physical
execution; the TS loop reaches the simulator only through this bridge.  Method
names and parameters follow docs/embodied/INTERFACE_CONTRACT_V15.md.
"""
from __future__ import annotations

from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

#: Node->Host RPC method -> MCP tool (closed set, fixed by the contract).
EMBODIED_METHOD_MAP = {
    "embodied.observe": "embodied_observe",
    "embodied.kinematic_precheck": "embodied_kinematic_precheck",
    "embodied.cell_execute": "embodied_python_cell",
    "embodied.verify_scene": "embodied_verify_scene",
    "embodied.distill_skill": "embodied_distill_skill",
}

#: TS camelCase -> Python snake_case for the keys that differ.
_PARAM_MAP = {
    "sessionId": "session_id",
    "taskFamily": "task_family",
    "skillName": "skill_name",
    "obligationIds": "obligation_ids",
    "imagesPolicy": "images_policy",
    "includeImages": "include_images",
}


class EmbodiedHostBridge:
    def __init__(self, service: ZygosEmbodiedMcpService | None = None, *,
                 backend_kind: str | None = None):
        self.service = service or ZygosEmbodiedMcpService(backend_kind=backend_kind)

    def handle(self, method: str, params: dict | None) -> dict:
        tool = EMBODIED_METHOD_MAP.get(method)
        if tool is None:
            raise ValueError(f"unknown embodied method {method!r}")
        return self.service.call(tool, self._adapt(params or {}))

    @staticmethod
    def _adapt(params: dict) -> dict:
        return {_PARAM_MAP.get(key, key): value for key, value in params.items()}

    def close(self) -> None:
        self.service.close()


__all__ = ["EMBODIED_METHOD_MAP", "EmbodiedHostBridge"]
