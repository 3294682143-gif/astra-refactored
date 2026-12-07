# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""RSI skill distillation (baseline): verified trajectory -> zero-LLM skill.

Successful cells are composed into a single ``run(robo)`` program with debug
prints/show calls stripped and perception kept dynamic (robo.locate).  The
dual admission gate: (1) static audit with no blocked names / denied imports,
(2) regression on 3 unseen random layout seeds requiring >= 2 passes and zero
collision.  Admitted skills are frozen with a SHA-256 manifest (Phase 4 adds
stronger parameterization and knowledge-base re-ingestion).

Stage 1 additions: probe-only cells are stripped before freezing, regression
runs on the SAME physics engine as the source session (no cross-tier
certification), and the manifest records provenance / backend_tier.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path

from .backend import Ledger
from .backend_factory import create_backend
from .cell_sandbox import StatefulRobotCellSandbox
from .robot_base import DualArmRobot
from .sandbox_audit import audit_source, blocked_names

SKILLS_DIR = Path(__file__).resolve().parent / "rsi_skills"
REGRESSION_SEEDS = (101, 202, 303)
#: Read-only probe calls; a cell whose top-level statements are ALL of these
#: (or plain assignments of them) is exploration-only and never enters a skill.
READ_ONLY_CALLS = ("print", "dir", "locate", "back_project", "show", "display",
                   "repr", "str", "len", "vars")
PROVENANCES = ("live_maas_llm", "scripted_baseline")


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _is_read_only_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        return _call_name(node) in READ_ONLY_CALLS
    return isinstance(node, (ast.Constant, ast.Name, ast.Tuple, ast.List, ast.Dict))


def _is_probe_only_cell(cell: str) -> bool:
    """True when every top-level statement is a read-only probe.

    Anything else — helper definitions, indirect manipulation calls such as
    ``pick_place(...)``, motion primitives — is KEPT, so cells that mutate the
    scene through a previously defined helper are never stripped by mistake.
    """
    try:
        tree = ast.parse(cell)
    except SyntaxError:
        return False  # unparseable code is kept so the audit can flag it
    if not tree.body:
        return True
    for stmt in tree.body:
        if isinstance(stmt, ast.Expr) and _is_read_only_expr(stmt.value):
            continue
        if isinstance(stmt, ast.Assign) and _is_read_only_expr(stmt.value):
            continue
        return False
    return True


def _strip_debug_lines(code: str) -> str:
    """Remove debug output WITHOUT deleting physical side effects.

    Live cells often wrap a stateful call in print(): ``print(robo.set_gripper(...))``.
    Deleting that whole line would strip the actual grasp/release and silently
    produce a physically broken skill.  A pure single-call print wrapper is
    unwrapped (call kept, print dropped); mixed prints containing robo calls are
    kept verbatim (harmless stdout); only call-free debug lines are removed.
    """
    kept = []
    for line in code.splitlines():
        stripped = line.strip()
        if stripped.startswith(("robo.show(", "display(")):
            continue
        if stripped.startswith("print("):
            inner = stripped[len("print("):-1] if stripped.endswith(")") else ""
            if inner.startswith("robo."):
                indent = line[:len(line) - len(line.lstrip())]
                kept.append(indent + inner)
            elif "robo." in inner:
                kept.append(line)
            continue
        kept.append(line)
    return "\n".join(kept)


_TASK_ANSWER_PROGRAM = r'''
import math
import re
__astra_rsi_match = re.search(r"(\d+)\s*\+\s*\?\s*=\s*(\d+)", robo.task)
if __astra_rsi_match is not None:
    __astra_rsi_answer = int(__astra_rsi_match.group(2)) - int(__astra_rsi_match.group(1))
else:
    __astra_rsi_match = re.search(
        r"(\d+)\s*\*\s*x\s*([+-])\s*(\d+)\s*=\s*(\d+)", robo.task)
    if __astra_rsi_match is not None:
        __astra_rsi_a = int(__astra_rsi_match.group(1))
        __astra_rsi_b = int(__astra_rsi_match.group(3))
        if __astra_rsi_match.group(2) == "-":
            __astra_rsi_b = -__astra_rsi_b
        __astra_rsi_numerator = int(__astra_rsi_match.group(4)) - __astra_rsi_b
        assert __astra_rsi_numerator % __astra_rsi_a == 0
        __astra_rsi_answer = __astra_rsi_numerator // __astra_rsi_a
    else:
        __astra_rsi_match = re.search(
            r"(\d+)\s*\*\s*x\s*\^\s*2\s*([+-])\s*(\d+)\s*\*\s*x\s*=\s*(\d+)",
            robo.task)
        if __astra_rsi_match is None:
            __astra_rsi_answer = -1
        else:
            __astra_rsi_a = int(__astra_rsi_match.group(1))
            __astra_rsi_b = int(__astra_rsi_match.group(3))
            if __astra_rsi_match.group(2) == "-":
                __astra_rsi_b = -__astra_rsi_b
            __astra_rsi_c = -int(__astra_rsi_match.group(4))
            __astra_rsi_discriminant = __astra_rsi_b * __astra_rsi_b - 4 * __astra_rsi_a * __astra_rsi_c
            __astra_rsi_root = math.isqrt(__astra_rsi_discriminant)
            assert __astra_rsi_root * __astra_rsi_root == __astra_rsi_discriminant
            __astra_rsi_roots = []
            for __astra_rsi_numerator in (-__astra_rsi_b - __astra_rsi_root,
                                          -__astra_rsi_b + __astra_rsi_root):
                if __astra_rsi_numerator >= 0 and __astra_rsi_numerator % (2 * __astra_rsi_a) == 0:
                    __astra_rsi_roots.append(__astra_rsi_numerator // (2 * __astra_rsi_a))
            assert __astra_rsi_roots and all(
                value == __astra_rsi_roots[0] for value in __astra_rsi_roots)
            __astra_rsi_answer = __astra_rsi_roots[0]
assert 0 <= __astra_rsi_answer <= 9
'''


def _vec3(value: object) -> tuple[float, float, float] | None:
    try:
        values = list(value)  # type: ignore[arg-type]
    except TypeError:
        return None
    if len(values) != 3:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        return None
    return tuple(float(v) for v in values)


def _static_vec3(node: ast.AST) -> tuple[float, float, float] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    try:
        return _vec3(ast.literal_eval(node))
    except (ValueError, TypeError):
        return None


def _target_expression(target: str, task_family: str, source_answer: int | None) -> ast.expr:
    if task_family == "solve_equation" and source_answer is not None:
        match = re.fullmatch(r"(digit\s*)" + re.escape(str(source_answer)), target)
        if match:
            return ast.JoinedStr(values=[
                ast.Constant(value=match.group(1)),
                ast.FormattedValue(value=ast.Name(id="__astra_rsi_answer", ctx=ast.Load()),
                                   conversion=-1),
            ])
    return ast.Constant(value=target)


class _AnswerTargetTransformer(ast.NodeTransformer):
    def __init__(self, targets: dict[str, object], task_family: str, source_answer: int | None):
        self.targets = targets
        self.task_family = task_family
        self.source_answer = source_answer
        self.used = False

    def visit_Constant(self, node):
        if isinstance(node.value, str) and node.value in self.targets:
            replacement = _target_expression(node.value, self.task_family, self.source_answer)
            if isinstance(replacement, ast.JoinedStr):
                self.used = True
                return replacement
        return node


class _SourceCoordinateTransformer(ast.NodeTransformer):
    """Replace unique target-object anchors, never destination coordinates."""

    def __init__(self, initial_xyz: dict[str, object], targets: dict[str, object],
                 task_family: str, source_answer: int | None):
        self.initial_xyz = {name: _vec3(value) for name, value in initial_xyz.items()}
        self.targets = targets
        self.task_family = task_family
        self.source_answer = source_answer
        self.anchors: list[str] = []
        self.uses_answer = False

    def _replace(self, node):
        literal = _static_vec3(node)
        if literal is None:
            return self.generic_visit(node)
        destinations = [_vec3(value) for value in self.targets.values()]
        if any(destination is not None and _math_distance(literal, destination) <= 0.0006
               for destination in destinations):
            return self.generic_visit(node)
        candidates = []
        for target in self.targets:
            initial = self.initial_xyz.get(target)
            if initial is None:
                continue
            if (_math_distance(literal[:2], initial[:2]) <= 0.0006
                    and abs(literal[2] - initial[2]) <= 0.30):
                candidates.append(target)
        if len(candidates) != 1:
            return self.generic_visit(node)
        target = candidates[0]
        if target not in self.anchors:
            self.anchors.append(target)
        center_index = self.anchors.index(target)
        initial = self.initial_xyz[target]
        assert initial is not None
        center = ast.Name(id=f"__astra_rsi_center_{center_index}", ctx=ast.Load())
        values = [ast.BinOp(
            left=ast.Subscript(value=ast.Name(id=center.id, ctx=ast.Load()),
                               slice=ast.Constant(value=axis), ctx=ast.Load()),
            op=ast.Add(), right=ast.Constant(value=literal[axis] - initial[axis]),
        ) for axis in range(3)]
        replacement = ast.List(elts=values, ctx=ast.Load())
        if isinstance(_target_expression(target, self.task_family, self.source_answer), ast.JoinedStr):
            self.uses_answer = True
        return replacement

    visit_List = _replace
    visit_Tuple = _replace


def _math_distance(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum((left - right) ** 2 for left, right in zip(a, b)) ** 0.5


def _locate_prologue(anchors: list[str], task_family: str, source_answer: int | None) -> list[ast.stmt]:
    statements: list[ast.stmt] = []
    for index, target in enumerate(anchors):
        target_code = ast.unparse(_target_expression(target, task_family, source_answer))
        statements.extend(ast.parse(f'''
__astra_rsi_locate_{index} = robo.locate({target_code})
assert __astra_rsi_locate_{index}.found and not __astra_rsi_locate_{index}.ambiguous
__astra_rsi_center_{index} = list(__astra_rsi_locate_{index}.center_xyz)
''').body)
    return statements


class _DynamicArmTransformer(ast.NodeTransformer):
    def visit_Call(self, node):
        for keyword in node.keywords:
            if (keyword.arg == "arm" and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value in ("left", "right")):
                keyword.value = ast.Name(id="__astra_rsi_arm", ctx=ast.Load())
        if (_call_name(node) == "set_gripper" and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value in ("left", "right")):
            node.args[0] = ast.Name(id="__astra_rsi_arm", ctx=ast.Load())
        if _call_name(node) == "move_to" and not any(kw.arg == "yaw" for kw in node.keywords):
            node.keywords.append(ast.keyword(
                arg="yaw", value=ast.Name(id="__astra_rsi_yaw", ctx=ast.Load())))
        return self.generic_visit(node)


def _refresh_dynamic_arm_after_locates(tree: ast.Module) -> ast.Module:
    body = []
    for statement in tree.body:
        body.append(statement)
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        target = statement.targets[0]
        if not (isinstance(target, ast.Name) and isinstance(statement.value, ast.Call)
                and _call_name(statement.value) == "locate"):
            continue
        body.extend(ast.parse(f'''
__astra_rsi_holding = robo.holding
if not any(__astra_rsi_holding.values()):
    __astra_rsi_arm = "left" if {target.id}.center_xyz[0] < 0.0 else "right"
    __astra_rsi_yaw = -90.0 if __astra_rsi_arm == "left" else 0.0
''').body)
    tree.body = body
    return tree


def _is_release_only_cell(tree: ast.Module) -> bool:
    commands = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) == "set_gripper" and len(node.args) >= 2:
            if isinstance(node.args[1], ast.Constant):
                commands.append(node.args[1].value)
    return "open" in commands and "close" not in commands


def _gripper_commands(tree: ast.Module) -> list[str]:
    commands = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) == "set_gripper" and len(node.args) >= 2:
            if isinstance(node.args[1], ast.Constant):
                commands.append(node.args[1].value)
    return commands


def _cycle_target(tree: ast.Module) -> str | None:
    targets = {ast.dump(node.args[0]) for node in ast.walk(tree)
               if isinstance(node, ast.Call) and _call_name(node) == "locate" and node.args}
    return next(iter(targets)) if len(targets) == 1 else None


def _deduplicate_repeated_cycles(cells: list[str]) -> list[str]:
    """Drop later complete close->open recovery cycles for the same target."""
    result = list(cells)
    while True:
        cycles = []
        for index, cell in enumerate(result):
            try:
                tree = ast.parse(cell)
            except SyntaxError:
                continue
            commands = _gripper_commands(tree)
            if "close" not in commands:
                continue
            target = _cycle_target(tree)
            if target is None:
                continue
            for release in range(index + 1, len(result)):
                try:
                    release_commands = _gripper_commands(ast.parse(result[release]))
                except SyntaxError:
                    continue
                if "close" in release_commands:
                    break
                if "open" in release_commands:
                    cycles.append((target, index, release))
                    break
        seen = set()
        duplicate = None
        for target, grasp, release in cycles:
            if target in seen:
                duplicate = (grasp, release)
                break
            seen.add(target)
        if duplicate is None:
            return result
        grasp, release = duplicate
        result = result[:grasp] + result[release + 1:]


def parameterize_cells(cell_history: list[str], *, initial_xyz: dict[str, object],
                       targets: dict[str, object], task_family: str,
                       source_answer: int | None = None) -> list[str]:
    """Generalize source-session coordinates and equation targets through AST."""
    if source_answer is None and task_family == "solve_equation":
        answers = set()
        for target in targets:
            match = re.fullmatch(r"digit\s*(\d+)", target)
            if match:
                answers.add(int(match.group(1)))
        if len(answers) == 1:
            source_answer = answers.pop()
    result = []
    dynamic_arm = False
    for cell in cell_history:
        try:
            tree = ast.parse(cell)
        except SyntaxError:
            result.append(cell)
            continue
        answer = _AnswerTargetTransformer(targets, task_family, source_answer)
        tree = answer.visit(tree)
        coordinates = _SourceCoordinateTransformer(initial_xyz, targets, task_family, source_answer)
        tree = coordinates.visit(tree)
        prologue: list[ast.stmt] = []
        physical = not _is_probe_only_cell(cell)
        if physical and len(targets) == 1 and not dynamic_arm:
            if task_family == "solve_equation" and source_answer is not None:
                prologue.extend(ast.parse(_TASK_ANSWER_PROGRAM).body)
            anchors = coordinates.anchors or [next(iter(targets))]
            prologue.extend(_locate_prologue(anchors, task_family, source_answer))
            prologue.extend(ast.parse(
                "__astra_rsi_arm = 'left' if __astra_rsi_center_0[0] < 0.0 else 'right'\n"
                "__astra_rsi_yaw = -90.0 if __astra_rsi_arm == 'left' else 0.0"
            ).body)
            dynamic_arm = True
        elif physical:
            if (answer.used or coordinates.uses_answer) and not dynamic_arm:
                prologue.extend(ast.parse(_TASK_ANSWER_PROGRAM).body)
            if not dynamic_arm:
                prologue.extend(_locate_prologue(coordinates.anchors, task_family, source_answer))
        if physical and dynamic_arm and _is_release_only_cell(tree):
            prologue.extend(ast.parse("__astra_rsi_yaw = 0.0").body)
        tree.body = prologue + tree.body
        result.append(ast.unparse(ast.fix_missing_locations(tree)))
    if dynamic_arm:
        transformed = []
        for cell in result:
            try:
                tree = ast.parse(cell)
            except SyntaxError:
                transformed.append(cell)
            else:
                tree = _DynamicArmTransformer().visit(tree)
                transformed.append(ast.unparse(ast.fix_missing_locations(
                    _refresh_dynamic_arm_after_locates(tree))))
        result = transformed
    return _deduplicate_repeated_cycles(result)


def synthesize_skill_code(cell_history: list[str]) -> str:
    """Compose successful cells into one run(robo) program (dynamic locate).

    Probe-only cells (only locate/print/dir/show-class read-only statements)
    are stripped so frozen skills carry no exploratory noise; helper definitions
    and indirect manipulation calls are kept, and dynamic robo.locate inside
    mutating cells survives so new seeds never reuse stale layout.
    """
    body: list[str] = []
    for cell in cell_history:
        if _is_probe_only_cell(cell):
            continue
        for line in _strip_debug_lines(cell).splitlines():
            body.append("    " + line if line.strip() else "")
        body.append("")
    return "def run(robo):\n" + "\n".join(body).rstrip() + "\n"


_SAFE_SKILL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def distill_from_session(service, session_id: str, task_family: str, skill_name: str, *,
                         backend_kind: str | None = None,
                         provenance: str = "scripted_baseline") -> dict:
    if not isinstance(skill_name, str) or not _SAFE_SKILL_NAME.fullmatch(skill_name):
        return {"admitted": False, "reason": "invalid skill_name"}
    session = service.session(session_id)
    if not session.cell_history:
        return {"admitted": False, "reason": "no verified cells to distill"}
    # Regression runs on the SAME physics engine as the session, so a skill
    # cannot be certified on Tier-1 while the trajectory was Tier-2 (or vice versa).
    kind = backend_kind or getattr(session, "backend_kind", None) or "cpu"
    if all(_is_probe_only_cell(cell) for cell in session.cell_history):
        return {"admitted": False, "reason": "only probe-only cells; nothing physical to distill"}
    equation = getattr(session.backend, "equation", {}) or {}
    source_answer = equation.get("answer") if isinstance(equation, dict) else None
    parameterized = parameterize_cells(
        session.cell_history,
        initial_xyz=getattr(session.backend, "initial_xyz", {}),
        targets=getattr(session.backend, "targets", {}),
        task_family=task_family,
        source_answer=source_answer,
    )
    skill_code = synthesize_skill_code(parameterized)
    replay_cells = [_strip_debug_lines(cell) for cell in parameterized
                    if not _is_probe_only_cell(cell)]
    flags = audit_source(skill_code)
    blocked = blocked_names(skill_code)
    denied = [flag for flag in flags if flag.startswith("import:")]
    details = []
    passed = 0
    for seed in REGRESSION_SEEDS:
        backend = create_backend(task_family, seed=seed, backend=kind)
        robot = DualArmRobot(backend, ledger=Ledger())
        sandbox = StatefulRobotCellSandbox(robot)
        try:
            result = sandbox.execute_cell(f"rsi-{skill_name}-{seed}",
                                          skill_code + "\nrun(robo)", timeout_s=30)
            collided = any(r.summary.get("collides") for r in robot._ledger.records)
            solved = backend.solved()
            ok = bool(result.ok and solved and not collided)
            passed += int(ok)
            details.append({"seed": seed, "solved": solved, "collided": collided,
                            "exception": result.exception, "primitive_calls": result.primitive_calls,
                            "last_tool": robot._ledger.records[-1].tool if robot._ledger.records else None,
                            "holding": dict(getattr(backend, "holding", {}))})
        finally:
            sandbox.close_all()
            close = getattr(backend, "close", None)
            if callable(close):
                close()
    zero_collision = all(not detail["collided"] for detail in details)
    admitted = not blocked and not denied and passed >= 2 and zero_collision
    digest = hashlib.sha256(skill_code.encode("utf-8")).hexdigest()
    payload = {
        "skill_name": skill_name, "task_family": task_family, "admitted": admitted,
        "skill_sha256": digest, "audit_flags": flags, "zero_collision": zero_collision,
        "replay_cells": replay_cells,
        "provenance": provenance if provenance in PROVENANCES else "scripted_baseline",
        "backend_tier": getattr(session.backend, "backend_tier", "tier1_cpu"),
        "seed_regression": {"pass": passed, "total": len(REGRESSION_SEEDS), "details": details},
    }
    if admitted:
        SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        (SKILLS_DIR / f"{skill_name}.py").write_text(skill_code, encoding="utf-8")
        (SKILLS_DIR / f"{skill_name}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**payload, "skill_code": skill_code}


__all__ = ["PROVENANCES", "READ_ONLY_CALLS", "REGRESSION_SEEDS", "SKILLS_DIR",
           "distill_from_session", "synthesize_skill_code"]
