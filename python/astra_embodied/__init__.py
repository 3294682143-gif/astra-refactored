"""Zygos-Embodied on AgentArts: PyRUA-style code-as-action execution layer.

Red lines: R-2 (no host eval of model code), R-3 (stateful execution is never
cached; disconnects latch OUTCOME_UNKNOWN), R-4 (four evidence tiers, never
upgraded).  See python/astra_embodied/NOTICE for the Apache-2.0 provenance.
"""
from .backend import (
    Backend,
    CallRecord,
    EVIDENCE_TIERS,
    EpisodeFinished,
    Ledger,
    OUTCOME_UNKNOWN,
    ToolError,
)
from .robot_base import (
    ArmState,
    BackProjectResult,
    DualArmRobot,
    GripperResult,
    LocateResult,
    MotionResult,
    RobotBase,
    api_reference,
)

__all__ = [
    "ArmState",
    "Backend",
    "BackProjectResult",
    "CallRecord",
    "DualArmRobot",
    "EVIDENCE_TIERS",
    "EpisodeFinished",
    "GripperResult",
    "Ledger",
    "LocateResult",
    "MotionResult",
    "OUTCOME_UNKNOWN",
    "RobotBase",
    "ToolError",
    "api_reference",
]
