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
    skill_code = synthesize_skill_code(session.cell_history)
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
                            "exception": result.exception})
        finally:
            sandbox.close_all()
            close = getattr(backend, "close", None)
            if callable(close):
                close()
    admitted = not blocked and not denied and passed >= 2
    digest = hashlib.sha256(skill_code.encode("utf-8")).hexdigest()
    payload = {
        "skill_name": skill_name, "task_family": task_family, "admitted": admitted,
        "skill_sha256": digest, "audit_flags": flags,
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
