# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Host side of the stateful isolated cell sandbox (red line R-2 / R-3).

One independent worker process per session_id, with persistent variables
across cells.  The worker holds no backend/credentials: robo.* calls arrive
here over the pipe, are executed by the trusted DualArmRobot and recorded in
its Ledger.  A watchdog kills runaway cells and latches the session
(OUTCOME_UNKNOWN semantics: no automatic replay, no further execution).
"""
from __future__ import annotations

import multiprocessing as mp
import tempfile
import time
from dataclasses import dataclass

from .cell_gate import RobotCellExecutionGate
from . import cell_worker

WATCHDOG_OUTCOME = "OUTCOME_UNKNOWN"


@dataclass
class CellResult:
    stdout: str = ""
    stderr: str = ""
    exception: str | None = None
    sandbox_flags: tuple[str, ...] = ()
    refused: str | None = None
    primitive_calls: int = 0
    env_steps: int = 0
    outcome: str | None = None
    displays: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.refused is None and self.exception is None


class StatefulRobotCellSandbox:
    """Duck-compatible with the AgentHost sandbox (available/identity/execute)."""

    available = True
    identity = "StatefulRobotCellSandbox(isolated-worker+RoboRpcProxy)"

    def __init__(self, robot, *, workspace: str | None = None, gate=None):
        self._robot = robot  # trusted DualArmRobot owning backend + ledger
        self._workspace = workspace or tempfile.mkdtemp(prefix="zygos-cell-")
        self._gate = gate or RobotCellExecutionGate()
        self._sessions: dict[str, tuple[mp.Process, mp.connection.Connection]] = {}
        self._locked: set[str] = set()

    # -- session lifecycle -----------------------------------------------------

    def start_session(self, session_id: str) -> None:
        if session_id in self._sessions:
            return
        if session_id in self._locked:
            raise RuntimeError("session is latched by the watchdog; use a new session_id")
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe(duplex=True)
        process = ctx.Process(
            target=cell_worker.worker_main, args=(child, self._workspace), daemon=True
        )
        process.start()
        child.close()
        if parent.poll(20):
            parent.recv()  # ready
        self._sessions[session_id] = (process, parent)

    def close(self, session_id: str) -> None:
        entry = self._sessions.pop(session_id, None)
        if entry is None:
            return
        process, conn = entry
        try:
            conn.send(("close", None))
        except (OSError, BrokenPipeError):
            pass
        process.join(timeout=3)
        if process.is_alive():
            process.terminate()
        conn.close()

    def close_all(self) -> None:
        for session_id in list(self._sessions):
            self.close(session_id)

    # -- execution ---------------------------------------------------------------

    def execute_cell(self, session_id: str, code: str, *, timeout_s: int = 30) -> CellResult:
        decision = self._gate.review(code, max_seconds=int(timeout_s))
        if not decision.admitted:
            return CellResult(refused=decision.reason, exception=decision.detail or decision.reason,
                              sandbox_flags=decision.sandbox_flags)
        if session_id in self._locked:
            return CellResult(refused="SESSION_LOCKED", outcome=WATCHDOG_OUTCOME,
                              exception="watchdog latched; start a new session")
        self.start_session(session_id)
        process, conn = self._sessions[session_id]
        ledger = self._robot._ledger
        calls_before = len(ledger.records)
        steps_before = self._robot._backend.env_steps() or 0
        try:
            conn.send(("exec", code))
        except (OSError, BrokenPipeError) as exc:
            return CellResult(exception=f"WorkerDied: {exc}", outcome=WATCHDOG_OUTCOME)
        deadline = time.monotonic() + min(float(timeout_s), 30.0)
        displays: list[str] = []
        payload = None
        while payload is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process.terminate()
                self._sessions.pop(session_id, None)
                self._locked.add(session_id)
                return CellResult(exception="TimeoutError: cell watchdog killed the worker",
                                  outcome=WATCHDOG_OUTCOME, sandbox_flags=decision.sandbox_flags)
            if not conn.poll(min(remaining, 0.1)):
                if not process.is_alive():
                    self._sessions.pop(session_id, None)
                    self._locked.add(session_id)
                    return CellResult(exception="WorkerDied: worker exited unexpectedly",
                                      outcome=WATCHDOG_OUTCOME, sandbox_flags=decision.sandbox_flags)
                continue
            message = conn.recv()
            tag = message[0]
            if tag == "rpc":
                _, name, args, kwargs = message
                try:
                    value = self._dispatch(name, args, kwargs)
                    conn.send(("rpc_result", value))
                except BaseException as exc:
                    conn.send(("rpc_error", f"{type(exc).__name__}: {exc}"))
            elif tag == "rpc_read":
                _, name = message
                try:
                    value = self._dispatch_read(name)
                    conn.send(("rpc_result", value))
                except BaseException as exc:
                    conn.send(("rpc_error", f"{type(exc).__name__}: {exc}"))
            elif tag == "display":
                displays.append(message[1])
            elif tag == "cell_result":
                payload = message[1]
        steps_after = self._robot._backend.env_steps() or 0
        return CellResult(
            stdout=payload["stdout"], stderr=payload["stderr"],
            exception=payload["exception"], sandbox_flags=decision.sandbox_flags,
            primitive_calls=len(ledger.records) - calls_before,
            env_steps=max(0, steps_after - steps_before), displays=tuple(displays),
        )

    def _dispatch_read(self, name: str):
        if name not in {"task", "holding"}:
            raise RuntimeError(f"property {name!r} is not readable from cells")
        value = getattr(self._robot, name)
        if callable(value):
            raise RuntimeError(f"property {name!r} must be a value")
        return value

    def _dispatch(self, name: str, args, kwargs):
        if name.startswith("_"):
            raise RuntimeError(f"private member {name!r} is not callable from cells")
        target = getattr(self._robot, name, None)
        if target is None or not callable(target):
            raise RuntimeError(f"unknown robo primitive {name!r}")
        return target(*args, **kwargs)


__all__ = ["CellResult", "StatefulRobotCellSandbox", "WATCHDOG_OUTCOME"]
