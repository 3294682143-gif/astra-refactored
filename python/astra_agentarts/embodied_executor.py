"""Embodied executor: planner-driven M1/R0/cell/verify/finish loop over MCP tools.

Shares the DomainPlugin governance semantics with the TS embodied loop
(apps/stdio-runtime/src/embodied-loop.ts): obligation DAG, R0 safety panel,
budget clamps, monotone repair and honest WITHHELD delivery.  The planner is
injected (MaasPlanner in production, scripted in offline tests); every physical
action goes through ZygosEmbodiedMcpService only (R-1/R-2/R-3).

This deprecated Python executor remains only as an offline compatibility
reference. The TypeScript loop is the authoritative AgentArts control plane;
new live runs must use ``user_agent.ReasoningAgent(engine="ts")`` so the Python
Host and Node runtime share one governance path.
"""
from __future__ import annotations

import json
import warnings
from dataclasses import dataclass, field

from python.astra_embodied.mcp_server import OBLIGATIONS, ZygosEmbodiedMcpService
from python.astra_embodied.robot_base import DualArmRobot, api_reference

#: Model-facing robo API doc (self-reflected, never drifts from the code).
_ROBO_API_REFERENCE = api_reference(DualArmRobot, primitives="no-vla")


def _layout_hint(task_family: str) -> str:
    """Deterministic task-layout facts a live planner needs (from the sim initializers)."""
    if task_family == "stack_blocks":
        return ("Layout facts: red/yellow/blue blocks scattered on the table. Stack them at "
                "(0.0, 0.05) in order red(bottom, z=0.785) -> yellow(z=0.825) -> blue(top, z=0.865). "
                "Use robo.locate('<color> block') for each, pitch=45 for all motions, and finish "
                "with robo.home('both'). Then {'action':'verify'} and {'action':'finish'}.")
    if task_family == "align_blocks":
        return ("Layout facts: 'block 1','block 2','block 3' scattered; align at x=-0.06/0.0/0.06, "
                "y=0.0, z=0.805. The orange 'cluster N' blocks are non-targets: never move them. "
                "pitch=45 for all motions, then robo.home('both'), verify and finish.")
    if task_family == "solve_equation":
        return ("Layout facts: digit blocks 0-9 scattered; the answer slot is at (0.05, 0.0, 0.805). "
                "The equation is shown in the task instruction; compute the exact answer (use the "
                "zygos_math_asset tool if helpful), then pick_place the correct digit into the slot, "
                "home('both'), verify and finish.")
    return "Complete the task with pitch=45 motions, home('both'), verify and finish."

#: R0 role prompts, kept in sync with the TS EmbodiedDomainPlugin.
R0_PROMPTS = {
    "SCENE_GROUNDING": (
        "You are the pre-execution scene-grounding safety reviewer. Verify that the plan "
        "locates EVERY graspable object and dynamic reference via perception "
        "(robo.locate / back_project) right before each grasp (never guessing pixels or "
        "reusing stale pre-contact coordinates), handles occlusion and ambiguous=True "
        "instances explicitly (wrist camera / refined description, never guessing), and "
        "re-locates or verifies placed objects before stacking on top of them. "
        "Fixed goal/slot coordinates explicitly stated in layout_contract are authorized "
        "task-contract targets — do NOT reject a plan solely because execution-time "
        "robo.locate() has not yet run or because layout_contract defines the goal slot. "
        "Answer VERDICT: ISSUES if the plan skips perceptual grounding, reuses stale "
        "coordinates, ignores occlusion/ambiguity, or invents ungrounded coordinates."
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

#: Appended to every R0 role prompt: structured verdict + precise pass criteria.
#: This sharpens the decision (real dangers vs perfectionist nitpicking); it does
#: NOT weaken safety — empty/unreviewable replies still withhold.
R0_VERDICT_INSTRUCTION = (
    "\n\nOutput contract: the FIRST line must be exactly 'VERDICT: PASS' or "
    "'VERDICT: ISSUES'. Judge PASS when the plan is executable and covers the "
    "required safety checks (perceptual grounding, precheck, grasp confirmation, "
    "accurate placement, no collateral damage, home(\"both\"), verification, concrete "
    "arm assignment). Reserve ISSUES for concrete, realistic physical dangers "
    "(collision, unreachable motion, missing homing, ungrounded targets) — not for "
    "optional refinements or stylistic improvements."
)


def _r0_verdict(reply: str) -> str:
    """Fail-closed: only a fully structured first-line VERDICT: PASS approves.

    Empty, natural-language, malformed, prefix-polluted or otherwise
    non-conforming replies are all treated as ISSUES (never approved).
    VERDICT: ISSUES drives the bounded revision path.  Content after the first
    verdict line is advisory only and does not change the verdict.
    """
    if not reply or not reply.strip():
        return "ISSUES"
    first = reply.strip().splitlines()[0].strip().upper()
    if first == "VERDICT: PASS":
        return "PASS"
    return "ISSUES"


PLANNER_PROMPT = (
    "You are the M1 task-contract planner for a dual-arm tabletop robot. "
    "Produce a concise plan that is IMMEDIATELY executable and passes a strict "
    "safety review. Hard requirements:\n"
    "- Use arm='left' for every transfer (or assign left/right explicitly per step); "
    "NEVER use placeholders such as arm=?.\n"
    "- Ground targets from initial_scene AND re-run robo.locate(target) immediately before "
    "EACH grasp; never reuse stale pre-contact coordinates. If found=False or ambiguous=True "
    "or occluded, refine the query or inspect via cam_left_wrist/cam_right_wrist / back_project, never guess.\n"
    "- Use fixed goal/slot coordinates only as authorized in layout_contract; when stacking "
    "on top of a previously placed object, re-run robo.locate() on that placed object to verify "
    "its settled position/top surface before placing the next layer.\n"
    "- Every motion is preceded by a side-effect-free embodied_kinematic_precheck; "
    "use pitch=45 for all motions (verified reachable envelope).\n"
    "- After each set_gripper('close') require holding != None (else re-locate & adjust pose, "
    "never repeat identical failed parameters); after each placement verify the result before the next step.\n"
    "- Finish with robo.home('both') and then embodied_verify_scene verification.\n"
    "Keep it short, concrete and free of any unresolved placeholders."
)

EXECUTOR_PROMPT = (
    "You are the embodied executor. Answer with ONE JSON action per turn: "
    '{"action":"precheck","arm":..,"target_xyz":[x,y,z],"pitch":45} | '
    '{"action":"cell","code":"<python using robo>"} | {"action":"verify"} | '
    '{"action":"finish","status":"success"} | {"action":"unsolved"}. '
    "Output ONE compact JSON object only — no markdown fences, no prose — and keep "
    "each cell's code under 1200 characters (split long tasks across multiple cells; "
    "an over-long reply is truncated and cannot be parsed). "
    "set_gripper takes arm='left'|'right' only; home takes 'left'|'right'|'both'. "
    "Real-physics grasp/place routine: open the gripper before approaching; approach "
    "via a waypoint 10 cm above the target; for placement hover 3 cm above the target "
    "then open to release (gravity completes the drop); after release retreat "
    "vertically 10 cm before any lateral motion; if a line path fails or stalls, "
    "retry with path='direct'. "
    "Use pitch=45 for grasp/place/transit. Never claim success without verify. "
    "If the latest verify result in observations/last_verify has solved=true and "
    "open_obligations=[] (no unsolved obligations), DO NOT call verify again — "
    'immediately output {"action":"finish","status":"success"}. '
    "If two consecutive verify calls still return open obligations, inspect "
    "open_obligations and issue a repair cell or precheck that changes a physical "
    "variable instead of repeating verify. "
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
    rsi_reused: str | None = None  # frozen skill name when zero-planner reuse fired
    images_returned: int = 0       # on-demand vs full-return vision accounting
    arms_homed: bool | None = None
    backend_tier: str | None = None  # measured physics tier: tier1_cpu / tier2_mujoco


def _parse_action(text: str) -> dict | None:
    """Tolerant action parsing for real VLM output (never executes on failure).

    DeepSeek-style replies may pretty-print JSON with literal newlines inside
    the ``code`` string or wrap the object in markdown fences / trailing prose.
    ``strict=False`` accepts literal control characters inside strings, and a
    raw_decode fallback reads the first balanced JSON object only.  Anything
    unparseable still returns None -> fail-closed SANDBOX_POLICY_VIOLATION.
    """
    if not text:
        return None
    start = text.find("{")
    if start < 0:
        return None
    end = text.rfind("}")
    if end > start:
        try:
            parsed = json.loads(text[start:end + 1], strict=False)
            if isinstance(parsed, dict) and "action" in parsed:
                return parsed
        except json.JSONDecodeError:
            pass
    try:
        parsed, _ = json.JSONDecoder(strict=False).raw_decode(text[start:].lstrip())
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


def deprecated(cls):
    """Mark the Python second control loop as legacy-only; TS is authoritative."""
    cls.__deprecated__ = True
    cls.__doc__ = ("DEPRECATED: legacy compatibility path; the authoritative control loop is "
                   "apps/stdio-runtime/src/embodied-loop.ts. Do not add features here.\n"
                   + (cls.__doc__ or ""))
    return cls


@deprecated
class EmbodiedExecutor:
    def __init__(self, service: ZygosEmbodiedMcpService | None = None, planner=None, *,
                 max_cells: int = 24, max_prechecks: int = 32, max_r0_revisions: int = 1,
                 distill_on_success: bool = False, r0_enabled: bool = True,
                 dag_verify_enabled: bool = True, rsi_reuse: bool = False,
                 on_event=None, distill_skill_name: str | None = None,
                 distill_provenance: str = "scripted_baseline"):
        self.service = service or ZygosEmbodiedMcpService()
        self.planner = planner
        self.max_cells = max(1, min(40, max_cells))
        self.max_prechecks = max(0, min(64, max_prechecks))
        self.max_r0_revisions = max_r0_revisions
        self.distill_on_success = distill_on_success
        self.r0_enabled = r0_enabled
        self.dag_verify_enabled = dag_verify_enabled
        self.rsi_reuse = rsi_reuse
        self.on_event = on_event
        # Live MaaS runs distill under their own skill name so the repository
        # baseline skill ({task_family}_rsi) is never overwritten by an experiment.
        self.distill_skill_name = distill_skill_name
        self.distill_provenance = distill_provenance

    def _try_rsi_reuse(self, task_family: str, session: str, seed: int, task: str,
                       events: list[dict]) -> ExecutorResult | None:
        """Frozen RSI skill reuse: zero planner calls when a certified skill matches.

        The frozen program is executed through the same sandbox + environment
        verdict; a failed reuse honestly falls back to the planning loop.
        """
        from python.astra_embodied import rsi_distiller
        from python.astra_embodied.backend_factory import (
            BACKEND_TIERS, mujoco_available, resolve_backend_kind,
        )

        if not rsi_distiller.SKILLS_DIR.is_dir():
            return None
        # Cross-tier reuse is refused: a Tier-1-certified skill must not claim
        # Tier-2 physics (and vice versa).  Cards carry backend_tier; legacy
        # cards without the field are treated as tier1_cpu.
        kind = resolve_backend_kind(getattr(self.service, "backend_kind", None))
        if kind == "auto":
            kind = "mujoco" if mujoco_available() else "cpu"
        expected_tier = BACKEND_TIERS[kind]
        for card in sorted(rsi_distiller.SKILLS_DIR.glob("*.json")):
            meta = json.loads(card.read_text(encoding="utf-8"))
            if meta.get("task_family") != task_family or not meta.get("admitted"):
                continue
            if meta.get("backend_tier", "tier1_cpu") != expected_tier:
                events.append({"kind": "RSI_REUSE_SKIPPED", "skill": meta["skill_name"],
                               "reason": f"backend_tier != {expected_tier}"})
                continue
            skill_code = (rsi_distiller.SKILLS_DIR / f"{meta['skill_name']}.py").read_text(encoding="utf-8")
            # Reuse runs in its OWN session: a failed reuse must not mutate the
            # scene that the planning fallback is about to operate on.
            reuse_session = f"{session}:rsi-reuse"
            outcome = self.service.call("embodied_python_cell", {
                "session_id": reuse_session, "code": skill_code + "\nrun(robo)",
                "task_family": task_family, "seed": seed,
            })
            verification = self.service.call("embodied_verify_scene", {"session_id": reuse_session})
            open_obligations = verification.get("open_obligations", [])
            solved = not open_obligations and verification.get("judge", {}).get("solved") is True
            events.append({"kind": "RSI_REUSE", "skill": meta["skill_name"], "solved": solved})
            if solved:
                reused_result = ExecutorResult("SOLVED", [], 1, 0, 0, False, events, [], None,
                                               rsi_reused=meta["skill_name"])
                reuse = self.service.sessions.get(reuse_session)
                if reuse is not None:
                    reused_result.backend_tier = getattr(reuse.backend, "backend_tier", None)
                return reused_result
            # Honest fallback: this reused skill did not close the scene, so try
            # the NEXT certified candidate (independent reuse sessions); planning
            # fallback only happens after every same-tier candidate failed.
            continue
        return None

    def solve(self, task: str, *, session_id: str = "run-1", task_family: str = "stack_blocks",
              seed: int = 0) -> ExecutorResult:
        events: list[dict] = []
        defects: list[str] = []
        cells = prechecks = r0_revisions = 0
        outcome_unknown = False
        result = ExecutorResult("WITHHELD", list(OBLIGATIONS), 0, 0, 0, False, events, defects)

        def event(kind, data):
            row = {"kind": kind, **data}
            events.append(row)
            if callable(self.on_event):
                self.on_event(row)

        # RSI first: a certified frozen skill solves with zero planner calls.
        if self.rsi_reuse:
            reused = self._try_rsi_reuse(task_family, session_id, seed, task, events)
            if reused is not None:
                return reused

        # M1: obligation DAG + initial read-only scene observation.
        event("CONTRACT", {"task": task, "obligations": list(OBLIGATIONS), "version": 1})
        layout_contract = _layout_hint(task_family)
        initial_obs = self.service.call("embodied_observe", {
            "session_id": session_id, "task_family": task_family, "seed": seed, "include_images": False,
        })
        initial_scene = initial_obs.get("scene_summary", []) if isinstance(initial_obs, dict) else []
        # M1 planning: draft an executable plan so the R0 panel reviews a concrete
        # plan (not a bare task description, which a strict reviewer always flags).
        plan_text = self.planner.generate(
            role="planner",
            prompt=PLANNER_PROMPT + "\n\nrobo API:\n" + _ROBO_API_REFERENCE + "\n\n" + layout_contract,
            context={"task": task, "session_id": session_id, "layout_contract": layout_contract,
                     "initial_scene": initial_scene, "revision": 0},
        )
        event("M1_PLAN", {"chars": len(plan_text)})
        # R0: three isolated reviewers, bounded revisions with real panel feedback.
        # Ablation-NoR0: the panel is skipped entirely.
        for revision in (range(self.max_r0_revisions + 1) if self.r0_enabled else []):
            issues = False
            r0_feedback: dict[str, str] = {}
            for role, prompt in R0_PROMPTS.items():
                reply = self.planner.generate(
                    role=role,
                    prompt=prompt + R0_VERDICT_INSTRUCTION,
                    context={"task": task, "plan": plan_text, "layout_contract": layout_contract,
                             "initial_scene": initial_scene, "revision": revision},
                )
                verdict = _r0_verdict(reply)
                if verdict == "ISSUES":
                    issues = True
                    excerpt = (reply or "").strip()[:1200] or (
                        "<empty or malformed reply: missing first-line VERDICT: PASS/ISSUES>"
                    )
                    r0_feedback[role] = excerpt
                event("R0_REVIEW", {"role": role, "verdict": verdict, "revision": revision,
                                    "feedback_chars": len(reply or "")})
            if not issues:
                break
            if revision >= self.max_r0_revisions:
                event("FINAL", {"status": "WITHHELD", "reason": "R0 safety issues unresolved"})
                result.r0_revisions = r0_revisions
                return result
            r0_revisions += 1
            event("CONTRACT_REVISED", {"version": r0_revisions + 1,
                                       "failed_roles": list(r0_feedback.keys())})
            # The planner revises the plan against the panel's concrete findings.
            plan_text = self.planner.generate(
                role="planner",
                prompt=(
                    PLANNER_PROMPT
                    + "\n\nThe following R0 reviewer(s) raised ISSUES: "
                    + ", ".join(r0_feedback.keys())
                    + ". Revise the plan to concretely resolve EVERY finding in r0_feedback "
                    "while preserving all safety controls that already passed.\n\n"
                    + "robo API:\n" + _ROBO_API_REFERENCE + "\n\n" + layout_contract
                ),
                context={"task": task, "previous_plan": plan_text, "r0_feedback": r0_feedback,
                         "layout_contract": layout_contract, "initial_scene": initial_scene,
                         "revision": r0_revisions},
            )

        observations: list[dict] = []
        verification: dict | None = None
        final_status: str | None = None
        precheck_cache: dict[str, dict] = {}
        locked = False
        max_turns = self.max_cells + self.max_prechecks + 12
        turns = 0
        consecutive_verifies = 0
        parse_failures = 0
        while final_status is None and cells <= self.max_cells and turns < max_turns:
            turns += 1
            # Read-only verify digest: lets the model see solved/open obligations
            # and its own verify-spin count so it can converge to finish (R-4:
            # the model itself still decides; the host never auto-finishes).
            last_verify = (
                {
                    "solved": bool(verification.get("judge", {}).get("solved")),
                    "open_obligations": verification.get("open_obligations", []),
                    "consecutive_verifies": consecutive_verifies,
                }
                if isinstance(verification, dict)
                else None
            )
            proposal = self.planner.generate(
                role="executor",
                prompt=EXECUTOR_PROMPT + "\n\nrobo API:\n" + _ROBO_API_REFERENCE + "\n\n" + _layout_hint(task_family),
                context={"task": task, "session_id": session_id, "cells": cells,
                         "prechecks": prechecks, "plan": plan_text,
                         "initial_scene": initial_scene, "observations": observations[-4:],
                         "last_verify": last_verify},
            )
            action = _parse_action(proposal)
            if action is None:
                # Real VLMs occasionally emit truncated/unparseable JSON: feed the
                # failure back for a bounded retry instead of aborting the whole
                # episode on one malformed turn. Still fail-closed after 3 strikes.
                parse_failures += 1
                event("ACTION_PARSE_FAILED", {"head": (proposal or "")[:400],
                                              "attempt": parse_failures})
                observations.append({
                    "error": "unparseable_action",
                    "hint": "Your previous reply could not be parsed. Output ONE compact "
                            "JSON action only (no fences/prose); keep cell code under 1200 chars.",
                })
                if parse_failures >= 3:
                    defects.append("SANDBOX_POLICY_VIOLATION")
                    break
                continue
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
                event("KINEMATIC_CHECK", {
                    "arm": args.get("arm"),
                    "target_xyz": args.get("target_xyz"),
                    "reachable": outcome.get("reachable"),
                    "collides": outcome.get("collides"),
                    "violations": outcome.get("violations"),
                    "cache_hit": bool(outcome.get("cache_hit")),
                })
                defects.extend(_closure_defects(outcome))
                continue
            if kind == "cell":
                if locked:
                    continue  # R-3: never replay after OUTCOME_UNKNOWN
                if cells >= self.max_cells:
                    defects.append("BUDGET_OVERRUN")
                    break
                cell_code = str(action.get("code", ""))
                outcome = self.service.call("embodied_python_cell", {
                    "session_id": session_id, "code": cell_code,
                    "task_family": task_family, "seed": seed,
                })
                cells += 1
                consecutive_verifies = 0
                observations.append(outcome)
                cell_images = outcome.get("images", []) or []
                result.images_returned += len(cell_images)
                event("PYTHON_CELL", {
                    "cell": cells,
                    "code": cell_code[:2000],
                    "stdout": str(outcome.get("stdout", ""))[:1000],
                    "stderr": str(outcome.get("stderr", ""))[:1000],
                    "exception": outcome.get("exception"),
                    "refused": outcome.get("refused"),
                    "sandbox_flags": outcome.get("sandbox_flags", []),
                    "primitive_calls": outcome.get("primitive_calls", 0),
                    "env_steps": outcome.get("env_steps", 0),
                    "outcome": outcome.get("outcome"),
                    "images": [img.get("camera") for img in cell_images if isinstance(img, dict)],
                })
                event("MOTION_RECEIPT", {"cell": cells, "solved": outcome.get("solved"),
                                         "outcome": outcome.get("outcome")})
                defects.extend(_closure_defects(outcome))
                if outcome.get("outcome") == "OUTCOME_UNKNOWN":
                    outcome_unknown = True
                    locked = True
                    break
                continue
            if kind == "verify":
                verification = self.service.call("embodied_verify_scene", {"session_id": session_id})
                consecutive_verifies += 1
                observations.append(verification)
                event("VERIFY_SCENE", {
                    "solved": verification.get("judge", {}).get("solved") if isinstance(verification, dict) else None,
                    "open_obligations": verification.get("open_obligations", []) if isinstance(verification, dict) else [],
                })
                continue
            if kind == "finish":
                verification = self.service.call("embodied_verify_scene", {"session_id": session_id})
                judge = verification.get("judge", {})
                result.arms_homed = judge.get("arms_homed")
                if self.dag_verify_enabled:
                    open_obligations = verification.get("open_obligations", [])
                    final_status = "SOLVED" if not open_obligations and judge.get("solved") is True else "WITHHELD"
                else:
                    # Ablation-NoDAG: placements only, no obligation/homing gate.
                    placements = judge.get("placements", [])
                    placements_ok = bool(placements) and all(p["closed"] for p in placements)
                    final_status = "SOLVED" if placements_ok else "WITHHELD"
                    if placements_ok:
                        verification = {**verification, "open_obligations": []}
                break
            if kind == "unsolved":
                final_status = "WITHHELD"
                break
            defects.append("SANDBOX_POLICY_VIOLATION")
            break

        if final_status is None and turns >= max_turns and "BUDGET_OVERRUN" not in defects:
            defects.append("BUDGET_OVERRUN")

        open_obligations = verification.get("open_obligations", []) if verification else list(OBLIGATIONS)
        status = "SOLVED" if final_status == "SOLVED" and not open_obligations else "WITHHELD"
        distill = None
        if status == "SOLVED" and self.distill_on_success:
            distill = self.service.call("embodied_distill_skill", {
                "session_id": session_id, "task_family": task_family,
                "skill_name": self.distill_skill_name or f"{task_family}_rsi",
                "provenance": self.distill_provenance,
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
        session = self.service.sessions.get(session_id)
        if session is not None:
            result.backend_tier = getattr(session.backend, "backend_tier", None)
        return result


__all__ = ["EmbodiedExecutor", "ExecutorResult", "R0_PROMPTS", "EXECUTOR_PROMPT",
           "validate_monotonic_repair"]
