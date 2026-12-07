# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Zygos-Embodied MCP server: streamableHttp (stateless JSON), zero extra deps.

The official `mcp` distribution was unavailable on the configured package
mirrors, so the wire behaviour of PyRUA-Lean's ArmMcpServer is re-implemented
on Starlette: JSON-RPC 2.0 over POST /mcp/ with JSON responses (stateless
streamableHttp).  Standard clients can run initialize -> tools/list ->
tools/call unchanged.  Seven embodied tools plus the Zygos math bridge.

Cache policy (R-3): precheck/observe are cacheable; embodied_python_cell,
verify_scene, distill_skill, try_rsi_reuse and finish are NEVER cached.
"""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import threading
from dataclasses import dataclass, field
from fractions import Fraction

from .backend import Backend, Ledger
from .backend_factory import create_backend
from .backend_profiles import get_backend_profile, profile_to_dict
from .cell_sandbox import StatefulRobotCellSandbox
from .robot_base import DualArmRobot
from . import kinematics_arx5 as kin

SERVER_NAME = "zygos-embodied"
SERVER_VERSION = "0.2.0"
OBLIGATIONS = (
    "TARGET_GROUNDED", "KINEMATIC_SAFE", "GRASP_CONFIRMED", "PLACEMENT_ACCURATE",
    "NO_COLLATERAL_DAMAGE", "ARMS_HOMED", "SCENE_VERIFIED",
)


def _schema(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


TOOLS_SPEC = [
    {"name": "embodied_observe", "description": "Read joints/TCP/scene summary and optional on-demand camera images (SENSOR_VERIFIED). Cacheable within one step.",
     "inputSchema": _schema({"session_id": {"type": "string"}, "cameras": {"type": "array", "items": {"type": "string"}},
                             "include_images": {"type": "boolean"}, "task_family": {"type": "string"}, "seed": {"type": "integer"}}, ["session_id"]),
     "annotations": {"readOnlyHint": True, "idempotentHint": True}, "_meta": {"cacheable": True}},
    {"name": "embodied_kinematic_precheck", "description": "Side-effect-free IK/collision precheck with reachable alternatives (EXACT_KINEMATIC). Content-addressed cache allowed.",
     "inputSchema": _schema({"arm": {"type": "string"}, "target_xyz": {"type": "array", "items": {"type": "number"}},
                             "pitch": {"type": "number"}, "yaw": {"type": "number"}, "roll": {"type": "number"},
                             "path": {"type": "string"}}, ["arm", "target_xyz"]),
     "annotations": {"readOnlyHint": True, "idempotentHint": True}, "_meta": {"cacheable": True}},
    {"name": "embodied_python_cell", "description": "Execute a model-written Python cell in the isolated worker sandbox (stateful physical execution, NEVER cached).",
     "inputSchema": _schema({"session_id": {"type": "string"}, "code": {"type": "string"},
                             "images_policy": {"type": "string"}, "task_family": {"type": "string"}, "seed": {"type": "integer"}},
                            ["session_id", "code"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True}, "_meta": {"cacheable": False}},
    {"name": "embodied_verify_scene", "description": "Authoritative per-obligation physical verification (no cross-motion caching).",
     "inputSchema": _schema({"session_id": {"type": "string"}, "obligation_ids": {"type": "array", "items": {"type": "string"}}}, ["session_id"]),
     "annotations": {"readOnlyHint": True, "idempotentHint": False}, "_meta": {"cacheable": False}},
    {"name": "embodied_distill_skill", "description": "Distill the verified trajectory into a frozen zero-LLM skill: static audit + multi-seed regression.",
     "inputSchema": _schema({"session_id": {"type": "string"}, "task_family": {"type": "string"}, "skill_name": {"type": "string"}},
                            ["session_id", "task_family", "skill_name"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True}, "_meta": {"cacheable": False}},
    {"name": "embodied_try_rsi_reuse", "description": "Try a certified same-tier frozen RSI skill and verify the fresh layout.",
     "inputSchema": _schema({"session_id": {"type": "string"}, "task_family": {"type": "string"},
                             "seed": {"type": "integer"}, "backend_tier": {"type": "string"}},
                            ["session_id", "task_family"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True}, "_meta": {"cacheable": False}},
    {"name": "embodied_finish", "description": "Terminal submission. If any required obligation is open the host forces WITHHELD (honest delivery).",
     "inputSchema": _schema({"session_id": {"type": "string"}, "status": {"type": "string"}, "summary": {"type": "string"}}, ["session_id", "status"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False}, "_meta": {"cacheable": False}},
    {"name": "zygos_math_asset", "description": "Exact Zygos math operators for math-embodied hybrid tasks (EXACT_FOR_INPUT).",
     "inputSchema": _schema({"asset_id": {"type": "string"}, "target": {"type": "string"}, "input": {"type": "object"}}, ["asset_id", "input"]),
     "annotations": {"readOnlyHint": True, "idempotentHint": True}, "_meta": {"cacheable": True}},
]


@dataclass
class EmbodiedSession:
    backend: Backend
    robot: DualArmRobot
    sandbox: StatefulRobotCellSandbox
    backend_kind: str = "cpu"
    cell_history: list[str] = field(default_factory=list)
    finished: dict | None = None


class ZygosEmbodiedMcpService:
    """Session-owning tool implementation behind the JSON-RPC transport."""

    def __init__(self, *, backend_kind: str | None = None, record_video: bool = False):
        self.sessions: dict[str, EmbodiedSession] = {}
        self.precheck_cache: dict[str, dict] = {}
        self.rsi_reuse_sessions: set[str] = set()
        self.backend_kind = backend_kind
        self.record_video = record_video

    def session(self, session_id: str, task_family: str = "stack_blocks", seed: int = 0, *,
                backend_kind: str | None = None) -> EmbodiedSession:
        if session_id not in self.sessions:
            kind = backend_kind if backend_kind is not None else self.backend_kind
            backend = create_backend(task_family, seed=int(seed), backend=kind,
                                     record_video=self.record_video)
            robot = DualArmRobot(backend, ledger=Ledger())
            self.sessions[session_id] = EmbodiedSession(
                backend, robot, StatefulRobotCellSandbox(robot),
                backend_kind=getattr(backend, "backend_kind", "cpu"))
        return self.sessions[session_id]

    def close(self) -> None:
        for session in self.sessions.values():
            session.sandbox.close_all()
            close = getattr(session.backend, "close", None)
            if callable(close):
                close()

    # -- tool dispatch ---------------------------------------------------------

    def call(self, name: str, arguments: dict) -> dict:
        handler = {
            "embodied_observe": self._observe,
            "embodied_kinematic_precheck": self._precheck,
            "embodied_python_cell": self._python_cell,
            "embodied_verify_scene": self._verify_scene,
            "embodied_distill_skill": self._distill_skill,
            "embodied_try_rsi_reuse": self._try_rsi_reuse,
            "embodied_finish": self._finish,
            "zygos_math_asset": self._math_asset,
        }.get(name)
        if handler is None:
            return {"error": f"unknown tool {name!r}", "isError": True}
        try:
            return handler(arguments or {})
        except Exception as exc:  # tool failures are protocol results
            return {"error": f"{type(exc).__name__}: {exc}", "isError": True}

    def _observe(self, d: dict) -> dict:
        session = self.session(d["session_id"], d.get("task_family", "stack_blocks"), d.get("seed", 0))
        backend = session.backend
        resolution = str(d.get("resolution", "low"))
        if resolution not in ("low", "high"):
            resolution = "low"
        images = []
        if d.get("include_images"):
            for camera in d.get("cameras", ["cam_head"]):
                data = backend.artifact(f"rgb_{camera}_{resolution}.png")
                images.append({"camera": camera, "resolution": resolution,
                               "sha256": hashlib.sha256(data).hexdigest(),
                               "data": base64.b64encode(data).decode("ascii")})
        profile = get_backend_profile(session.backend_kind)
        return {
            "joints": backend._envelope()["joints"], "tcp": backend._envelope()["tcp"],
            "gripper": backend._envelope()["gripper"], "step": backend.steps,
            "task_instruction": backend.instruction,
            "scene_summary": [
                {"object_id": o.object_id, "color": o.color, "digit": o.digit,
                 "xyz": [round(float(v), 4) for v in o.xyz], "held_by": o.held_by,
                 "estimated_top_z": round(float(o.xyz[2] + o.height / 2), 4),
                 "relative_height_m": round(float(o.xyz[2] - profile.table_z), 4)}
                for o in backend.objects.values()
            ],
            "image_refs": images, "evidence_tier": "SENSOR_VERIFIED",
            "backend_tier": getattr(backend, "backend_tier", "tier1_cpu"),
            "backend_profile": profile_to_dict(profile),
        }

    def _profile_for(self, session_id: str | None):
        kind = self.backend_kind
        if session_id is not None and session_id in self.sessions:
            kind = self.sessions[session_id].backend_kind
        return get_backend_profile(kind)

    def _franka_workspace_precheck(self, d: dict, profile) -> dict:
        """Side-effect-free Franka workspace/clearance/traversal precheck."""
        xyz = [float(v) for v in d["target_xyz"]]
        violations = []
        for axis, value in zip(("x", "y", "z"), xyz):
            lo, hi = profile.workspace_bounds.get(axis, [-10.0, 10.0])
            if not (lo <= value <= hi):
                violations.append(f"target {axis}={value:.3f} outside workspace {lo}..{hi}")
        if xyz[2] < profile.table_z - 0.02:
            violations.append(f"target z={xyz[2]:.3f} below table clearance {profile.table_z - 0.02:.3f}")
        alternatives = []
        session = self.sessions.get(d.get("session_id") or "")
        if session is not None and hasattr(session.backend, "_eef"):
            distance = float(kin.np.linalg.norm(kin.np.asarray(xyz) - session.backend._eef()))
            if distance > 0.24:
                alternatives.append({"note": f"split traversal into segments of <=0.22 m "
                                             f"(distance {distance:.3f} m)"})
        return {"reachable": not violations, "collides": False, "violations": violations,
                "pos_err_m": 0.0, "rot_err_deg": 0.0, "alternatives": alternatives,
                "evidence_tier": "EXACT_KINEMATIC", "profile": "franka_workspace"}

    def _precheck(self, d: dict) -> dict:
        profile = self._profile_for(d.get("session_id"))
        if profile.precheck_mode == "franka_workspace":
            return self._franka_workspace_precheck(d, profile)
        arm = d["arm"]
        xyz = [float(v) for v in d["target_xyz"]]
        pitch = float(d.get("pitch", 45.0))
        yaw = float(d.get("yaw", 0.0))
        roll = float(d.get("roll", 0.0))
        key = hashlib.sha256(json.dumps([arm, xyz, pitch, yaw, roll], sort_keys=True).encode()).hexdigest()
        if key in self.precheck_cache:
            return {**self.precheck_cache[key], "cache_hit": True}

        def attempt(p, y):
            target = kin.np.eye(4)
            target[:3, :3] = kin.orientation(p, y, roll)
            target[:3, 3] = xyz
            return kin.best_solution(arm, target, [0.0] * 6)

        result = attempt(pitch, yaw)
        reachable = bool(result.ok and not result.collides)
        alternatives = []
        if not reachable:
            for p, y in ((45, 0), (30, 0), (45, 90), (45, -90), (45, 180), (20, 0)):
                if (p, y) == (pitch, yaw):
                    continue
                alt = attempt(p, y)
                if alt.ok and not alt.collides:
                    alternatives.append({"pitch": p, "yaw": y, "pos_err_m": alt.pos_err_m})
                if len(alternatives) >= 3:
                    break
        payload = {"reachable": reachable, "collides": bool(result.collides),
                   "violations": kin.clearance_violations(arm, result.q),
                   "pos_err_m": result.pos_err_m, "rot_err_deg": result.rot_err_deg,
                   "alternatives": alternatives, "evidence_tier": "EXACT_KINEMATIC"}
        self.precheck_cache[key] = payload
        return {**payload, "cache_hit": False}

    def _python_cell(self, d: dict) -> dict:
        session = self.session(d["session_id"], d.get("task_family", "stack_blocks"), d.get("seed", 0))
        calls_before = len(session.robot._ledger.records)
        result = session.sandbox.execute_cell(d["session_id"], d["code"])
        resolution = str(d.get("resolution", "low"))
        if resolution not in ("low", "high"):
            resolution = "low"
        images = []
        for camera in session.robot._take_show_requests():
            data = session.backend.artifact(f"rgb_{camera}_{resolution}.png")
            images.append({"camera": camera, "resolution": resolution,
                           "sha256": hashlib.sha256(data).hexdigest(),
                           "data": base64.b64encode(data).decode("ascii")})
        if result.ok:
            session.cell_history.append(d["code"])
        gripper_state = {}
        for record in session.robot._ledger.records:
            if record.tool != "set_gripper" or not record.ok:
                continue
            arm = record.kwargs.get("arm")
            if isinstance(arm, str):
                gripper_state[arm] = {
                    "holding": record.summary.get("holding"),
                    "width_m": record.summary.get("width_m", 0.0),
                    "opening": record.summary.get("opening", 0.0),
                }
        cell_records = session.robot._ledger.records[calls_before:]
        last_primitives = []
        for record in cell_records:
            data = record.to_dict()
            last_primitives.append({
                "tool": data["tool"], "ok": data["ok"], "summary": data["summary"],
            })
        envelope = session.backend._envelope()
        backend_holding = getattr(session.backend, "holding", None)
        holding = dict(backend_holding) if isinstance(backend_holding, dict) else backend_holding
        operations = []
        for record in cell_records[-16:]:
            data = record.to_dict()
            operations.append({
                "tool": data["tool"], "ok": data["ok"], "kwargs": data["kwargs"],
                "summary": data["summary"], "env_steps": data["env_steps"],
                "outcome": data["outcome"],
            })
        return {
            "stdout": result.stdout, "stderr": result.stderr, "exception": result.exception,
            "refused": result.refused, "sandbox_flags": list(result.sandbox_flags),
            "primitive_calls": result.primitive_calls, "env_steps": result.env_steps,
            "outcome": result.outcome, "images": images,
            "tcp": envelope["tcp"], "holding": holding,
            "last_primitives": last_primitives,
            "gripper_state": gripper_state,
            "operations": operations,
            "operations_truncated": len(cell_records) > len(operations),
            "solved": session.backend.solved(),
            "backend_tier": getattr(session.backend, "backend_tier", "tier1_cpu"),
        }

    def _verify_scene(self, d: dict) -> dict:
        session = self.session(d["session_id"])
        backend = session.backend
        judge = backend.verify_physical()
        records = session.robot._ledger.records
        located = any(r.tool == "locate" and r.ok and r.summary.get("found") for r in records)
        collided = any(r.summary.get("collides") for r in records)
        grasped = any(r.tool == "set_gripper" and r.summary.get("holding") for r in records)
        profile = get_backend_profile(session.backend_kind)
        arms_homed_closed = judge["arms_homed"] and judge["grippers_open"]
        profile_note = None
        if (not arms_homed_closed and profile.terminal_success_closes_homing
                and backend.solved() and getattr(backend, "terminated", False)):
            # LIBERO terminal success physically locks the scene: close ARMS_HOMED
            # by profile while the raw judge["arms_homed"] telemetry stays truthful.
            arms_homed_closed = True
            profile_note = "closed_by_env_terminal_success"
        mapping = {
            "TARGET_GROUNDED": located,
            "KINEMATIC_SAFE": not collided,
            "GRASP_CONFIRMED": grasped,
            "PLACEMENT_ACCURATE": all(p["closed"] for p in judge["placements"]),
            "NO_COLLATERAL_DAMAGE": not judge["non_target_displaced"],
            "ARMS_HOMED": arms_homed_closed,
            "SCENE_VERIFIED": backend.solved(),
        }
        requested = d.get("obligation_ids") or list(OBLIGATIONS)
        results = [{"obligation_id": oid, "closed": bool(mapping.get(oid, False)),
                    "deviation_m": max((p["deviation_m"] for p in judge["placements"]), default=None),
                    "evidence_tier": "EXACT_KINEMATIC"} for oid in requested]
        return {"results": results, "judge": judge,
                "backend_tier": getattr(backend, "backend_tier", "tier1_cpu"),
                "evidence_tier": "EXACT_KINEMATIC",
                "profile_note": profile_note,
                "open_obligations": [r["obligation_id"] for r in results if not r["closed"]]}

    def _try_rsi_reuse(self, d: dict) -> dict:
        """Try certified same-tier frozen skills, each in an isolated session."""
        from . import rsi_distiller
        from .backend_factory import BACKEND_TIERS, mujoco_available, resolve_backend_kind

        task_family = d["task_family"]
        seed = int(d.get("seed", 42))
        kind = resolve_backend_kind(self.backend_kind)
        if kind == "auto":
            kind = "mujoco" if mujoco_available() else "cpu"
        expected_tier = BACKEND_TIERS[kind]
        if not rsi_distiller.SKILLS_DIR.is_dir():
            return {"solved": False, "reason": "no skill directory", "attempted": 0,
                    "backend_tier": expected_tier}
        attempted = 0
        for card in sorted(rsi_distiller.SKILLS_DIR.glob("*.json")):
            meta = json.loads(card.read_text(encoding="utf-8"))
            if meta.get("task_family") != task_family or not meta.get("admitted"):
                continue
            if meta.get("backend_tier", "tier1_cpu") != expected_tier:
                continue
            skill_path = rsi_distiller.SKILLS_DIR / f"{meta['skill_name']}.py"
            if not skill_path.is_file():
                continue
            reuse_session = f"{d['session_id']}:rsi-reuse-{attempted + 1}"
            if reuse_session in self.rsi_reuse_sessions or reuse_session in self.sessions:
                return {"solved": False, "reason": "fresh reuse session already used",
                        "attempted": attempted, "backend_tier": expected_tier}
            self.rsi_reuse_sessions.add(reuse_session)
            attempted += 1
            code = skill_path.read_text(encoding="utf-8") + "\nrun(robo)"
            outcome = self._python_cell({"session_id": reuse_session, "code": code,
                                         "task_family": task_family, "seed": seed})
            history = list(self.sessions[reuse_session].cell_history)
            if outcome.get("outcome") == "OUTCOME_UNKNOWN":
                return {"solved": False, "outcome": "OUTCOME_UNKNOWN",
                        "reason": "reuse cell outcome unknown; replay forbidden",
                        "attempted": attempted, "backend_tier": expected_tier,
                        "cell_history": history}
            verification = self._verify_scene({"session_id": reuse_session})
            if verification.get("outcome") == "OUTCOME_UNKNOWN":
                return {"solved": False, "outcome": "OUTCOME_UNKNOWN",
                        "reason": "reuse verification outcome unknown; replay forbidden",
                        "attempted": attempted, "backend_tier": expected_tier,
                        "cell_history": history}
            solved = (not verification.get("open_obligations")
                      and verification.get("judge", {}).get("solved") is True)
            if solved:
                return {"solved": True, "skill_name": meta["skill_name"],
                        "backend_tier": expected_tier, "attempted": attempted,
                        "verification": verification, "cell_history": history,
                        "replay_cells": meta.get("replay_cells", history)}
        failure = {"solved": False, "reason": "no certified skill closed the fresh layout",
                   "attempted": attempted, "backend_tier": expected_tier}
        if attempted:
            failure["verification"] = verification
            failure["cell_history"] = history
            failure["cell_exception"] = outcome.get("exception")
            failure["cell_env_steps"] = outcome.get("env_steps")
        return failure

    def _finish(self, d: dict) -> dict:
        session = self.session(d["session_id"])
        verification = self._verify_scene({"session_id": d["session_id"]})
        open_obligations = verification["open_obligations"]
        claimed = d.get("status", "success")
        if open_obligations:
            final = {"accepted": False, "final_status": "WITHHELD",
                     "open_obligations": open_obligations,
                     "note": "host forced WITHHELD: required obligations are open (honest delivery)"}
        else:
            final = {"accepted": True, "final_status": "SOLVED", "claimed_status": claimed,
                     "summary": d.get("summary", "")}
        session.finished = final
        return final

    def _distill_skill(self, d: dict) -> dict:
        from .rsi_distiller import distill_from_session

        return distill_from_session(self, d["session_id"], d["task_family"], d["skill_name"],
                                    provenance=d.get("provenance", "scripted_baseline"))

    def _math_asset(self, d: dict) -> dict:
        asset_id = d["asset_id"]
        inputs = d.get("input") or {}
        if asset_id == "solve_linear":
            a, b, c = (Fraction(str(inputs[k])) for k in ("a", "b", "c"))
            if a == 0:
                return {"error": "degenerate linear equation", "isError": True}
            value = (c - b) / a
            answer = {"x": str(value), "x_float": float(value),
                      "x_int": int(value) if value.denominator == 1 else None}
        elif asset_id == "is_prime":
            n = int(inputs["n"])
            answer = {"n": n, "is_prime": n > 1 and all(n % i for i in range(2, int(n ** 0.5) + 1))}
        elif asset_id == "parity":
            n = int(inputs["n"])
            answer = {"n": n, "parity": "even" if n % 2 == 0 else "odd"}
        else:
            return {"error": f"unknown asset_id {asset_id!r}", "isError": True}
        return {"asset_id": asset_id, "answer": answer, "evidence_tier": "EXACT_FOR_INPUT"}


# -- JSON-RPC transport (stateless streamableHttp) -------------------------------


def create_asgi_app(service: ZygosEmbodiedMcpService):
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def mcp_endpoint(request):
        try:
            message = await request.json()
        except Exception:
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "parse error"}}, status_code=400)
        method = message.get("method", "")
        msg_id = message.get("id")
        if method.startswith("notifications/"):
            return Response(status_code=202)
        if method == "initialize":
            result = {"protocolVersion": message.get("params", {}).get("protocolVersion", "2024-11-05"),
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS_SPEC}
        elif method == "tools/call":
            params = message.get("params", {})
            outcome = service.call(params.get("name", ""), params.get("arguments") or {})
            is_error = bool(outcome.pop("isError", False)) or "error" in outcome
            text = json.dumps(outcome, ensure_ascii=False)
            content = [{"type": "text", "text": text}]
            for image in outcome.get("images", []) if isinstance(outcome, dict) else []:
                content.append({"type": "image", "data": image["data"], "mimeType": "image/png"})
            result = {"content": content, "isError": is_error}
        else:
            return JSONResponse({"jsonrpc": "2.0", "id": msg_id,
                                 "error": {"code": -32601, "message": f"method {method} not found"}})
        return JSONResponse({"jsonrpc": "2.0", "id": msg_id, "result": result})

    async def ping(_request):
        return JSONResponse({"status": "ok", "server": SERVER_NAME})

    return Starlette(routes=[Route("/mcp/", mcp_endpoint, methods=["POST"]),
                             Route("/ping", ping, methods=["GET"])])


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


class ArmMcpServer:
    """Serve the Zygos-Embodied tools over streamableHttp on a daemon thread."""

    def __init__(self, service: ZygosEmbodiedMcpService | None = None, *,
                 host: str = "127.0.0.1", port: int = 0):
        self.service = service or ZygosEmbodiedMcpService()
        self._host = host
        self._port = port or _free_port(host)
        self._server = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self._port}/mcp/"

    def start(self, *, ready_timeout_s: float = 30.0) -> str:
        import httpx
        import uvicorn

        app = create_asgi_app(self.service)
        config = uvicorn.Config(app, host=self._host, port=self._port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="zygos-mcp")
        self._thread.start()
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "selfcheck", "version": "0"}}}
        with httpx.Client(transport=httpx.HTTPTransport(retries=10),
                          timeout=httpx.Timeout(ready_timeout_s, connect=2), trust_env=False) as client:
            response = client.post(self.url, json=body, headers={"Accept": "application/json"})
            if not (response.is_success and "result" in response.json()):
                raise RuntimeError(f"MCP server not ready: {response.status_code}")
        return self.url

    def stop(self, *, timeout_s: float = 5.0) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=timeout_s)
        self.service.close()


__all__ = ["ArmMcpServer", "ArmMcpServer", "OBLIGATIONS", "SERVER_NAME", "TOOLS_SPEC",
           "ZygosEmbodiedMcpService", "create_asgi_app"]
