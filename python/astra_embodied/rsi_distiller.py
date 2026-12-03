# Copyright 2026 PyRUA-Lean Contributors (Apache-2.0); Zygos-Embodied implementation.
"""RSI skill distillation (baseline): verified trajectory -> zero-LLM skill.

Successful cells are composed into a single ``run(robo)`` program with debug
prints/show calls stripped and perception kept dynamic (robo.locate).  The
dual admission gate: (1) static audit with no blocked names / denied imports,
(2) regression on 3 unseen random layout seeds requiring >= 2 passes and zero
collision.  Admitted skills are frozen with a SHA-256 manifest (Phase 4 adds
stronger parameterization and knowledge-base re-ingestion).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .backend import Ledger
from .cell_sandbox import StatefulRobotCellSandbox
from .robot_base import DualArmRobot
from .sandbox_audit import audit_source, blocked_names
from .sim_backend_cpu import CpuTabletopDualArmBackend

SKILLS_DIR = Path(__file__).resolve().parent / "rsi_skills"
REGRESSION_SEEDS = (101, 202, 303)


def _strip_debug_lines(code: str) -> str:
    kept = []
    for line in code.splitlines():
        stripped = line.strip()
        if stripped.startswith(("print(", "robo.show(", "display(")):
            continue
        kept.append(line)
    return "\n".join(kept)


def synthesize_skill_code(cell_history: list[str]) -> str:
    """Compose successful cells into one run(robo) program (dynamic locate)."""
    body: list[str] = []
    for cell in cell_history:
        for line in _strip_debug_lines(cell).splitlines():
            body.append("    " + line if line.strip() else "")
        body.append("")
    return "def run(robo):\n" + "\n".join(body).rstrip() + "\n"


_SAFE_SKILL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def distill_from_session(service, session_id: str, task_family: str, skill_name: str) -> dict:
    if not isinstance(skill_name, str) or not _SAFE_SKILL_NAME.fullmatch(skill_name):
        return {"admitted": False, "reason": "invalid skill_name"}
    session = service.session(session_id)
    if not session.cell_history:
        return {"admitted": False, "reason": "no verified cells to distill"}
    skill_code = synthesize_skill_code(session.cell_history)
    flags = audit_source(skill_code)
    blocked = blocked_names(skill_code)
    denied = [flag for flag in flags if flag.startswith("import:")]
    details = []
    passed = 0
    for seed in REGRESSION_SEEDS:
        backend = CpuTabletopDualArmBackend(task_family, seed=seed)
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
    admitted = not blocked and not denied and passed >= 2
    digest = hashlib.sha256(skill_code.encode("utf-8")).hexdigest()
    payload = {
        "skill_name": skill_name, "task_family": task_family, "admitted": admitted,
        "skill_sha256": digest, "audit_flags": flags,
        "seed_regression": {"pass": passed, "total": len(REGRESSION_SEEDS), "details": details},
    }
    if admitted:
        SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        (SKILLS_DIR / f"{skill_name}.py").write_text(skill_code, encoding="utf-8")
        (SKILLS_DIR / f"{skill_name}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**payload, "skill_code": skill_code}


__all__ = ["REGRESSION_SEEDS", "SKILLS_DIR", "distill_from_session", "synthesize_skill_code"]
