from __future__ import annotations

import ast
from types import SimpleNamespace

from python.astra_embodied.cell_sandbox import StatefulRobotCellSandbox
from python.astra_embodied.rsi_distiller import parameterize_cells, synthesize_skill_code


def test_coordinate_parameterization_preserves_destination_and_unrelated_literals():
    history = [
        "r = robo.move_to([0.1, 0.0, 0.805], arm='right')\n"
        "robo.set_gripper('right', 'close')\n"
        "robo.move_to([0.05, 0.0, 0.815], arm='right')\n"
        "robo.move_to([0.7, 0.4, 0.9], arm='left')",
    ]
    cells = parameterize_cells(
        history,
        initial_xyz={"digit 5": (0.1, 0.0, 0.785), "other": (0.7, 0.4, 0.8)},
        targets={"digit 5": (0.05, 0.0, 0.785)},
        task_family="solve_equation",
        source_answer=5,
    )

    code = cells[0]
    assert "robo.locate(f'digit {__astra_rsi_answer}')" in code
    assert "robo.set_gripper(__astra_rsi_arm, 'close')" in code
    assert "__astra_rsi_center_0[2] + 0.02" in code
    assert "[0.05, 0.0, 0.815]" in code
    assert "[0.7, 0.4, 0.9]" in code
    assert "0.1, 0.0, 0.805" not in code
    ast.parse(code)


def test_non_target_and_ambiguous_coordinate_asts_remain_unchanged():
    source = "robo.move_to([0.4, 0.2, 0.9], arm='left')"
    non_target = parameterize_cells(
        [source], initial_xyz={"other": (0.4, 0.2, 0.8)},
        targets={"wanted": (0.0, 0.0, 0.8)}, task_family="stack_blocks",
    )[0]
    move_call = next(
        node for node in ast.walk(ast.parse(non_target))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "move_to"
    )
    assert ast.literal_eval(move_call.args[0]) == [0.4, 0.2, 0.9]
    assert isinstance(move_call.keywords[0].value, ast.Name)
    assert move_call.keywords[0].value.id == "__astra_rsi_arm"

    ambiguous = parameterize_cells(
        [source],
        initial_xyz={"first": (0.4, 0.2, 0.8), "second": (0.4, 0.2, 0.8)},
        targets={"first": (0.0, 0.0, 0.8), "second": (0.1, 0.0, 0.8)},
        task_family="stack_blocks",
    )[0]
    assert ast.dump(ast.parse(ambiguous)) == ast.dump(ast.parse(source))


def test_duplicate_same_target_close_open_cycle_is_removed():
    history = [
        "loc = robo.locate('digit 5')\nrobo.set_gripper('right', 'close')",
        "robo.set_gripper('right', 'open')",
        "loc = robo.locate('digit 5')\nrobo.set_gripper('right', 'close')",
        "robo.set_gripper('right', 'open')",
        "robo.home('both')",
    ]
    cells = parameterize_cells(
        history,
        initial_xyz={"digit 5": (0.1, 0.0, 0.785)},
        targets={"digit 5": (0.05, 0.0, 0.785)},
        task_family="solve_equation",
        source_answer=5,
    )

    assert len(cells) == 3
    assert sum("close" in cell for cell in cells) == 1
    assert "home('both')" in cells[-1]


class _FakeRobot:
    def __init__(self, task, expected_target):
        self.task = task
        self.expected_target = expected_target
        self._ledger = SimpleNamespace(records=[])
        self._backend = SimpleNamespace(env_steps=lambda: 0)

    def locate(self, text):
        found = text == self.expected_target
        return SimpleNamespace(
            found=found,
            ambiguous=False,
            center_xyz=(0.1, 0.0, 0.785),
        )

    def move_to(self, xyz, **kwargs):
        return SimpleNamespace(ok=True)

    def inspect(self):
        return {"holding": {"left": None, "right": None}}

    @property
    def holding(self):
        return {"left": None, "right": None}


def _runtime_answer_skill():
    cells = parameterize_cells(
        ["r = robo.move_to([0.1, 0.0, 0.805], arm='right')\nassert r.ok"],
        initial_xyz={"digit 5": (0.1, 0.0, 0.785)},
        targets={"digit 5": (0.05, 0.0, 0.785)},
        task_family="solve_equation",
        source_answer=5,
    )
    return synthesize_skill_code(cells) + "\nrun(robo)"


def test_runtime_answer_parser_handles_supported_forms_in_sandbox():
    code = _runtime_answer_skill()
    cases = [
        ("solve 7 + ? = 12", "digit 5", True),
        ("solve 2 + ? = 6", "digit 4", True),
        ("solve 4*x+5=17", "digit 3", True),
        ("solve 3*x^2-6*x=9", "digit 3", True),
        ("solve 7 + ? = 99", "digit 87", False),
        ("solve unknown", "digit 5", False),
        ("solve 0*x+5=17", "digit 3", False),
        ("solve 3*x^2-6*x=10", "digit 3", False),
    ]
    for task, expected, should_pass in cases:
        sandbox = StatefulRobotCellSandbox(_FakeRobot(task, expected))
        try:
            result = sandbox.execute_cell(f"answer-{task}", code, timeout_s=10)
            assert result.ok is should_pass, (task, result.exception)
        finally:
            sandbox.close_all()


def test_distill_rejects_any_collision_even_with_two_successful_seeds(tmp_path, monkeypatch):
    from python.astra_embodied import rsi_distiller

    class FakeBackend:
        backend_tier = "tier2_mujoco"
        initial_xyz = {}
        targets = {}
        equation = {}

        def __init__(self, solved, collided):
            self._solved = solved
            self.collided = collided
            self.holding = {"left": None, "right": None}

        def solved(self):
            return self._solved

        def close(self):
            return None

    class FakeRobot:
        def __init__(self, backend, ledger=None):
            record = SimpleNamespace(tool="move_to", summary={"collides": backend.collided})
            self._ledger = SimpleNamespace(records=[record])

    class FakeSandbox:
        def __init__(self, robot):
            self.robot = robot

        def execute_cell(self, session_id, code, timeout_s=30):
            return SimpleNamespace(ok=True, exception=None, primitive_calls=1)

        def close_all(self):
            return None

    backends = {
        101: FakeBackend(False, True),
        202: FakeBackend(True, False),
        303: FakeBackend(True, False),
    }
    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path)
    monkeypatch.setattr(rsi_distiller, "create_backend", lambda family, seed, backend: backends[seed])
    monkeypatch.setattr(rsi_distiller, "DualArmRobot", FakeRobot)
    monkeypatch.setattr(rsi_distiller, "StatefulRobotCellSandbox", FakeSandbox)

    session = SimpleNamespace(
        cell_history=["robo.home('both')"], backend_kind="mujoco", backend=FakeBackend(True, False)
    )
    service = SimpleNamespace(session=lambda session_id: session)
    result = rsi_distiller.distill_from_session(
        service, "collision-negative", "solve_equation", "collision_negative"
    )

    assert result["seed_regression"]["pass"] == 2
    assert result["zero_collision"] is False
    assert result["admitted"] is False
    assert list(tmp_path.iterdir()) == []
