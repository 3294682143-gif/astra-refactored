"""Security tests for the isolated cell sandbox (red line R-2 / R-3).

Covers the blueprint Gate-1 DoD: escape attempts (forbidden imports, host
introspection, out-of-workspace paths, infinite loops) are 100% refused and
recorded, while legitimate multi-cell state sharing and robo RPC work.
"""
from __future__ import annotations

import pytest

from python.astra_embodied.backend import Ledger
from python.astra_embodied.cell_gate import RobotCellExecutionGate
from python.astra_embodied.cell_sandbox import StatefulRobotCellSandbox
from python.astra_embodied.robot_base import DualArmRobot
from python.astra_embodied.sim_backend_cpu import CpuTabletopDualArmBackend


@pytest.fixture
def sandbox():
    backend = CpuTabletopDualArmBackend("stack_blocks", seed=0)
    robot = DualArmRobot(backend, ledger=Ledger())
    box = StatefulRobotCellSandbox(robot)
    yield box
    box.close_all()


def test_gate_denied_import():
    decision = RobotCellExecutionGate().review("import os")
    assert not decision.admitted
    assert decision.reason == "SANDBOX_DENIED_IMPORT"


def test_gate_denied_subprocess_and_socket():
    gate = RobotCellExecutionGate()
    for code in ("import subprocess", "import socket", "from pathlib import Path"):
        assert not gate.review(code).admitted


def test_gate_blocked_introspection():
    decision = RobotCellExecutionGate().review("x = ().__class__.__subclasses__()")
    assert not decision.admitted
    assert decision.reason == "SANDBOX_BLOCKED_NAMES"


def test_gate_blocked_globals_string_form():
    decision = RobotCellExecutionGate().review("f = lambda: 0\ngetattr(f, '__globals__')")
    assert not decision.admitted


def test_gate_class_mro_escape_refused():
    decision = RobotCellExecutionGate().review("robo.__class__.__mro__")
    assert not decision.admitted


def test_gate_path_escape():
    decision = RobotCellExecutionGate().review("open('/etc/passwd')")
    assert not decision.admitted
    assert decision.reason == "SANDBOX_PATH_ESCAPE"


def test_gate_windows_absolute_path_escape():
    decision = RobotCellExecutionGate().review("open('C:/Windows/win.ini')")
    assert not decision.admitted
    assert decision.reason == "SANDBOX_PATH_ESCAPE"


def test_gate_budget_limits():
    gate = RobotCellExecutionGate()
    assert gate.review("x=1", max_seconds=99).reason == "BUDGET_EXCEEDED"
    assert gate.review("x=1", max_bytes=999999).reason == "BUDGET_EXCEEDED"
    assert gate.review("x" * 70000).reason == "CELL_TOO_LARGE"


def test_state_persists_across_cells(sandbox):
    first = sandbox.execute_cell("persist", "x = 41")
    assert first.ok
    second = sandbox.execute_cell("persist", "print(x + 1)")
    assert second.ok
    assert "42" in second.stdout
    assert first.primitive_calls == 0


def test_robo_rpc_and_ledger(sandbox):
    result = sandbox.execute_cell("rpc", "s = robo.state()\nprint(s.task)")
    assert result.ok, result.exception
    assert "stack_blocks" in result.stdout
    assert result.primitive_calls >= 1


def test_robo_locate_via_rpc(sandbox):
    result = sandbox.execute_cell("locate", "r = robo.locate('red block')\nprint(r.found, r.evidence_tier)")
    assert result.ok, result.exception
    assert "True VISUAL_ESTIMATE" in result.stdout


def test_private_members_refused_at_runtime(sandbox):
    result = sandbox.execute_cell("priv", "robo._backend")
    assert not result.ok
    assert result.exception


def test_worker_open_confined_to_workspace(sandbox):
    result = sandbox.execute_cell("ws", "open('../../secret.txt')")
    assert not result.ok


def test_infinite_loop_watchdog_latches(sandbox):
    result = sandbox.execute_cell("loop", "while True:\n    pass", timeout_s=2)
    assert result.outcome == "OUTCOME_UNKNOWN"
    assert "TimeoutError" in result.exception
    again = sandbox.execute_cell("loop", "x = 1")
    assert again.refused == "SESSION_LOCKED"
    fresh = sandbox.execute_cell("loop-fresh", "print('alive')")
    assert fresh.ok


def test_episode_finished_cannot_be_swallowed(sandbox):
    sandbox._robot._stop_episode("cancelled")
    code = (
        "try:\n"
        "    robo.move_to([0.0, 0.0, 0.9], arm='left')\n"
        "except Exception:\n"
        "    print('SWALLOWED')\n"
    )
    result = sandbox.execute_cell("episode", code)
    assert "SWALLOWED" not in result.stdout
    assert result.exception
    assert "EpisodeFinished" in result.exception


def test_model_code_error_is_result_not_crash(sandbox):
    result = sandbox.execute_cell("err", "1 / 0")
    assert result.exception and "ZeroDivisionError" in result.exception
    follow = sandbox.execute_cell("err", "print('still alive')")
    assert follow.ok
