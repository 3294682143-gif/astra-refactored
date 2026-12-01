# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""Isolated worker process for model-written cells (red line R-2).

Runs in a separate process: no simulator, no credentials, no filesystem root
beyond the workspace.  The only channel out is RoboRpcProxy - every robo.*
call is forwarded over the pipe to the host, which owns the backend/ledger.
EpisodeFinished is re-raised as BaseException so policy code cannot swallow it.
"""
from __future__ import annotations

import contextlib
import io

from .backend import EpisodeFinished
from .sandbox_audit import make_builtins


class RoboRpcProxy:
    """Policy-facing robo object: every public method becomes an RPC call."""

    def __init__(self, conn):
        object.__setattr__(self, "_conn", conn)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        conn = object.__getattribute__(self, "_conn")

        def call(*args, **kwargs):
            conn.send(("rpc", name, args, kwargs))
            kind, payload = conn.recv()
            if kind == "rpc_error":
                error_type, _, text = str(payload).partition(":")
                if error_type == "EpisodeFinished":
                    raise EpisodeFinished(text.strip())
                raise RuntimeError(payload)
            return payload

        return call


def worker_main(conn, workspace: str) -> None:
    """Entry point of the isolated cell worker (spawned by the host)."""
    namespace = {
        "__name__": "__cell__",
        "__builtins__": make_builtins(workspace),
        "robo": RoboRpcProxy(conn),
        "display": lambda value: conn.send(("display", repr(value))),
    }
    conn.send(("ready", None))
    while True:
        try:
            message = conn.recv()
        except (EOFError, OSError):
            break
        tag = message[0]
        if tag == "close":
            break
        if tag != "exec":
            continue
        _, code = message
        stdout, stderr = io.StringIO(), io.StringIO()
        error = None
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exec(compile(code, "<cell>", "exec"), namespace)  # isolated worker only
        except BaseException as exc:  # model-code failures are results, not crashes
            error = f"{type(exc).__name__}: {exc}"
        conn.send(("cell_result", {
            "stdout": stdout.getvalue()[-8192:],
            "stderr": stderr.getvalue()[-4096:],
            "exception": error,
        }))
    conn.close()


__all__ = ["RoboRpcProxy", "worker_main"]
