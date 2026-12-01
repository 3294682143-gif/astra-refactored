# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Pre-admission gate for model-written Python cells (red line R-2).

Static review BEFORE any execution: blocked introspection names, dangerous
imports and out-of-workspace paths are refused with closed-set reason codes;
remaining audit flags are recorded as sandbox_flags.  Execution itself happens
only in the isolated worker process (cell_sandbox.py), never on the host.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .sandbox_audit import audit_source, blocked_names

#: Imports that are always refused at the gate (network / OS / process escape).
DENIED_IMPORTS = frozenset({
    "os", "sys", "subprocess", "socket", "pathlib", "importlib", "ctypes",
    "multiprocessing", "threading", "shutil", "glob", "ssl", "http", "requests",
    "urllib", "signal", "resource", "fcntl", "winreg", "asyncio",
})

REASON_OK = "OK"
REASON_TOO_LARGE = "CELL_TOO_LARGE"
REASON_BUDGET = "BUDGET_EXCEEDED"
REASON_BLOCKED_NAMES = "SANDBOX_BLOCKED_NAMES"
REASON_DENIED_IMPORT = "SANDBOX_DENIED_IMPORT"
REASON_PATH_ESCAPE = "SANDBOX_PATH_ESCAPE"
REASON_SYNTAX = "CELL_SYNTAX_ERROR"


@dataclass(frozen=True)
class GateDecision:
    admitted: bool
    reason: str
    sandbox_flags: tuple[str, ...] = ()
    detail: str = ""


class RobotCellExecutionGate:
    """Duck-compatible with the host GenerativeExecutionGate review hook."""

    MAX_SECONDS = 30
    MAX_BYTES = 65536

    def review(self, code: str, *, max_seconds: int = MAX_SECONDS,
               max_bytes: int = MAX_BYTES) -> GateDecision:
        if not isinstance(code, str) or not code.strip():
            return GateDecision(False, REASON_SYNTAX, detail="empty cell")
        if len(code.encode("utf-8")) > min(max_bytes, self.MAX_BYTES):
            return GateDecision(False, REASON_TOO_LARGE)
        if max_seconds > self.MAX_SECONDS or max_bytes > self.MAX_BYTES:
            return GateDecision(False, REASON_BUDGET,
                                detail=f"limits: {self.MAX_SECONDS}s/{self.MAX_BYTES}B")
        import ast
        try:
            ast.parse(code)
        except SyntaxError as exc:
            return GateDecision(False, REASON_SYNTAX, detail=str(exc))
        blocked = blocked_names(code)
        if blocked:
            return GateDecision(False, REASON_BLOCKED_NAMES,
                                tuple(f"blocked:{name}" for name in blocked))
        flags = audit_source(code)
        denied = sorted({flag.split(":", 1)[1] for flag in flags
                         if flag.startswith("import:") and flag.split(":", 1)[1] in DENIED_IMPORTS})
        if denied:
            return GateDecision(False, REASON_DENIED_IMPORT, tuple(flags),
                                detail=",".join(denied))
        escapes = [flag for flag in flags if flag.startswith("escape:")]
        if escapes:
            return GateDecision(False, REASON_BLOCKED_NAMES, tuple(flags),
                                detail=",".join(escapes))
        if any(flag.startswith("path:") for flag in flags):
            return GateDecision(False, REASON_PATH_ESCAPE, tuple(flags))
        return GateDecision(True, REASON_OK, tuple(flags))


__all__ = ["DENIED_IMPORTS", "GateDecision", "RobotCellExecutionGate"]
