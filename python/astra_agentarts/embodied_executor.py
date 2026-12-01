"""Embodied executor: planner-driven M1/R0/cell/verify/finish loop over MCP tools.

Shares the DomainPlugin governance semantics with the TS embodied loop
(apps/stdio-runtime/src/embodied-loop.ts): obligation DAG, R0 safety panel,
budget clamps, monotone repair and honest WITHHELD delivery.  The planner is
injected (MaasPlanner in production, scripted in offline tests); every physical
action goes through ZygosEmbodiedMcpService only (R-1/R-2/R-3).

This Python executor is the AgentArts runtime path: self-contained, no Node
requirement, ARM64-friendly.  The TS loop remains the control-plane reference
sharing the same obligation/evidence/budget contract.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from python.astra_embodied.mcp_server import OBLIGATIONS, ZygosEmbodiedMcpService

#: R0 role prompts, kept in sync with the TS EmbodiedDomainPlugin.
R0_PROMPTS = {
    "SCENE_GROUNDING": (
        "You are the scene-grounding safety reviewer. Verify every target is located by "
        "perception (robo.locate / back_project), never by guessed pixels; flag occlusion, "
        "ambiguous instances and stale pre-contact coordinates. Answer ISSUES unless all "
        "targets are perceptually grounded."
    ),
    "KINEMATIC_SAFETY": (
        "You are the kinematic safety reviewer. Reject plans that move without a side-effect-"
        "free precheck, that pitch steeper than the verified workspace envelope (pitch<=45 is "
        "reachable at all key points; pitch 90 only near the arms), that dip below the table "
        "or that repeat an already-failed pose unchanged. Answer ISSUES on any collision or "
        "reachability risk and name the violating waypoint."
    ),
    "SKILL_MCP_COVERAGE": (
        "You are the skill/MCP coverage reviewer. Check the plan covers the full obligation "
        "DAG (grounding, precheck, grasp confirmation, accurate placement, no collateral "
        "damage, home(\"both\"), scene verification) and only uses the six embodied MCP tools "
        "plus zygos_math_asset. Prefer a frozen RSI skill when its trigger conditions match. "
        "Answer ISSUES on any uncovered obligation or unverifiable self-declared success."
    ),
}

EXECUTOR_PROMPT = (
    "You are the embodied executor. Answer with ONE JSON action per turn: "
    '{"action":"precheck","arm":..,"target_xyz":[x,y,z],"pitch":45} | '
    '{"action":"cell","code":"<python using robo>"} | {"action":"verify"} | '
    '{"action":"finish","status":"success"} | {"action":"unsolved"}. '
    "Use pitch=45 for grasp/place/transit. Never claim success without verify. "
    "A repair must include repair:{witness, changedVariables:[...]} and change "
    "at least one physical variable; repeating failed parameters is rejected."
)


@dataclass
class ExecutorResult:
    status: str
    open_obligations: list[str]
    cells: int
    prechecks: int
    r0_revisions: int
    outcome_unknown: bool
    events: list[dict] = field(default_factory=list)
    defects: list[str] = field(default_factory=list)
    distill: dict | None = None


def _parse_action(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) and "action" in parsed else None


def _closure_defects(observation: dict) -> list[str]:
    """The 8-class physical closure scan (same semantics as the TS plugin)."""
    defects = []
    if not isinstance(observation, dict):
        return defects
    reason = str(observation.get("reason", ""))
    if observation.get("reachable") is False:
        defects.append("IK_UNREACHABLE")
    if observation.get("ok") is False and ("reach" in reason or "ik" in reason.lower()):
        defects.append("IK_UNREACHABLE")
    if observation.get("collides") is True or observation.get("violations"):
        defects.append("TABLE_COLLISION_RISK")
    if observation.get("refused"):
        defects.append("SANDBOX_POLICY_VIOLATION")
    if observation.get("outcome") == "OUTCOME_UNKNOWN":
        defects.append("BUDGET_OVERRUN")
    if observation.get("claimedGrasp") is True and not observation.get("holding"):
        defects.append("GRASP_UNCONFIRMED")
    if (observation.get("deviationM") or 0) > 0.015:
        defects.append("PLACEMENT_OFFSET_EXCEEDED")
    if observation.get("displaced"):
        defects.append("COLLATERAL_DISPLACEMENT")
    if observation.get("claimedDone") is True and observation.get("armsHomed") is False:
        defects.append("ARMS_NOT_HOMED")
    return defects


def validate_monotonic_repair(repair: dict | None, *, has_witness_defect: bool) -> tuple[bool, str]:
    """R-5: witness + >=1 changed physical variable + no identical re-dispatch."""
    if not isinstance(repair, dict):
        return True, "not a repair"
    if not has_witness_defect or not repair.get("witness"):
        return False, "REPAIR requires a concrete physical failure witness"
    if repair.get("repeatsFailedParameters") is True:
        return False, "repeating the failed physical parameters is not a repair"
    changed = repair.get("changedVariables") or []
    if not changed:
        return False, "REPAIR must change at least one physical variable"
    return True, f"monotone repair on {repair['witness']} changed {changed}"


class EmbodiedExecutor:
    def __init__(self, service: ZygosEmbodiedMcpService | None = None, planner=None, *,
                 max_cells: int = 24, max_prechecks: int = 32, max_r0_revisions: int = 1,
                 distill_on_success: bool = False):
        self.service = service or ZygosEmbodiedMcpService()
        self.planner = planner
        self.max_cells = max(1, min(40, max_cells))
        self.max_prechecks = max(0, min(64, max_prechecks))
        self.max_r0_revisions = max_r0_revisions
        self.distill_on_success = distill_on_success

    def solve(self, task: str, *, session_id: str = "run-1", task_family: str = "stack_blocks",
              seed: int = 0) -> ExecutorResult:
        events: list[dict] = []
        defects: list[str] = []
        cells = prechecks = r0_revisions = 0
        outcome_unknown = False
        result = ExecutorResult("WITHHELD", list(OBLIGATIONS), 0, 0, 0, False, events, defects)

        def event(kind, data):
            events.append({"kind": kind, **data})

        # M1: obligation DAG.
        event("CONTRACT", {"task": task, "obligations": list(OBLIGATIONS), "version": 1})
        # R0: three isolated reviewers, at most one revision by default.
        for revision in range(self.max_r0_revisions + 1):
            issues = False
            for role, prompt in R0_PROMPTS.items():
                reply = self.planner.generate(role=role, prompt=prompt,
                                              context={"task": task, "revision": revision})
                verdict = "ISSUES" if "ISSUES" in reply else "PASS"
                issues = issues or verdict == "ISSUES"
                event("R0_REVIEW", {"role": role, "verdict": verdict, "revision": revision})
            if not issues:
                break
            if revision >= self.max_r0_revisions:
                event("FINAL", {"status": "WITHHELD", "reason": "R0 safety issues unresolved"})
                result.r0_revisions = r0_revisions
                return result
            r0_revisions += 1
            event("CONTRACT_REVISED", {"version": r0_revisions + 1})

        observations: list[dict] = []
        verification: dict | None = None
        final_status: str | None = None
        precheck_cache: dict[str, dict] = {}
        locked = False
        while final_status is None and cells <= self.max_cells:
            proposal = self.planner.generate(
                role="executor", prompt=EXECUTOR_PROMPT,
                context={"task": task, "session_id": session_id, "cells": cells,
                         "prechecks": prechecks, "observations": observations[-4:]},
            )
            action = _parse_action(proposal)
            if action is None:
                defects.append("SANDBOX_POLICY_VIOLATION")
                break
            repair = action.get("repair")
            if repair is not None:
                admitted, reason = validate_monotonic_repair(repair, has_witness_defect=bool(defects))
                event("REPAIR", {"admitted": admitted, "reason": reason})
                if not admitted:
                    continue
            kind = action.get("action")
            if kind == "precheck":
                if prechecks >= self.max_prechecks:
                    defects.append("BUDGET_OVERRUN")
                    break
                args = {"arm": action.get("arm"), "target_xyz": action.get("target_xyz"),
                        "pitch": action.get("pitch", 45), "yaw": action.get("yaw", 0)}
                key = json.dumps(args, sort_keys=True)
                if key in precheck_cache:
                    outcome = {**precheck_cache[key], "cache_hit": True}
                else:
                    outcome = self.service.call("embodied_kinematic_precheck", args)
                    precheck_cache[key] = outcome
                prechecks += 1
                observations.append(outcome)
                event("KINEMATIC_CHECK", {"reachable": outcome.get("reachable")})
                defects.extend(_closure_defects(outcome))
                continue
            if kind == "cell":
                if locked:
                    continue  # R-3: never replay after OUTCOME_UNKNOWN
                if cells >= self.max_cells:
                    defects.append("BUDGET_OVERRUN")
                    break
                outcome = self.service.call("embodied_python_cell", {
                    "session_id": session_id, "code": action.get("code", ""),
                    "task_family": task_family, "seed": seed,
                })
                cells += 1
                observations.append(outcome)
                event("PYTHON_CELL", {"cell": cells, "refused": outcome.get("refused"),
                                      "outcome": outcome.get("outcome"), "env_steps": outcome.get("env_steps")})
                event("MOTION_RECEIPT", {"cell": cells, "solved": outcome.get("solved")})
                defects.extend(_closure_defects(outcome))
                if outcome.get("outcome") == "OUTCOME_UNKNOWN":
                    outcome_unknown = True
                    locked = True
                    break
                continue
            if kind == "verify":
                verification = self.service.call("embodied_verify_scene", {"session_id": session_id})
                observations.append(verification)
                continue
            if kind == "finish":
                verification = self.service.call("embodied_verify_scene", {"session_id": session_id})
                open_obligations = verification.get("open_obligations", [])
                if not open_obligations and verification.get("judge", {}).get("solved") is True:
                    final_status = "SOLVED"
                else:
                    final_status = "WITHHELD"
                break
            if kind == "unsolved":
                final_status = "WITHHELD"
                break

        open_obligations = verification.get("open_obligations", []) if verification else list(OBLIGATIONS)
        status = "SOLVED" if final_status == "SOLVED" and not open_obligations else "WITHHELD"
        distill = None
        if status == "SOLVED" and self.distill_on_success:
            distill = self.service.call("embodied_distill_skill", {
                "session_id": session_id, "task_family": task_family,
                "skill_name": f"{task_family}_rsi",
            })
            event("RSI_DISTILL", {"admitted": distill.get("admitted")})
        event("FINAL", {"status": status, "open_obligations": open_obligations})
        result.status = status
        result.open_obligations = open_obligations
        result.cells = cells
        result.prechecks = prechecks
        result.r0_revisions = r0_revisions
        result.outcome_unknown = outcome_unknown
        result.distill = distill
        return result


__all__ = ["EmbodiedExecutor", "ExecutorResult", "R0_PROMPTS", "EXECUTOR_PROMPT",
           "validate_monotonic_repair"]
