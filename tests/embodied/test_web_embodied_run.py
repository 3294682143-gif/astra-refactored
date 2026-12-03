"""Stage 6.3: Web BFF embodied routing fields (DTO + SolverAdapter forwarding).

Offline and synchronous: no ASGI worker, no Node subprocess, no MaaS.
The end-to-end embodied chain itself is covered by the Host<->Node E2E and the
full-stack Tier-2 smoke; here we pin the Web routing contract precisely.
"""
from __future__ import annotations

from python.astra_web.contracts.dto import RunRequestDto
from python.astra_web.solver_adapter import SolverAdapter


class _FakeAgent:
    captured: dict = {}

    def __init__(self, client=None, **kwargs):
        _FakeAgent.captured = dict(kwargs)

    def solve(self, problem, metadata=None):
        return {
            "runStatus": "SOLVED", "status": "SOLVED", "domain": "embodied",
            "strictAcceptance": "PERFORMED", "openObligations": [],
            "candidate_verified": False, "events": [],
        }


def _solver():
    return SolverAdapter(client_factory=lambda: object(), agent_factory=_FakeAgent)


def test_dto_accepts_optional_embodied_fields_and_defaults():
    dto = RunRequestDto.model_validate({
        "problem": "stack the blocks", "domain": "embodied",
        "task_family": "stack_blocks", "seed": 0,
    })
    assert dto.domain == "embodied"
    assert dto.task_family == "stack_blocks"
    assert dto.seed == 0
    default = RunRequestDto.model_validate({"problem": "solve x+1=3"})
    assert default.domain is None
    assert default.task_family is None
    assert default.seed is None


def test_solver_adapter_forwards_embodied_fields():
    result = _solver()({
        "problem": "stack the blocks", "engine": "ts",
        "domain": "embodied", "task_family": "stack_blocks", "seed": 0,
    })
    assert _FakeAgent.captured["domain"] == "embodied"
    assert _FakeAgent.captured["task_family"] == "stack_blocks"
    assert _FakeAgent.captured["seed"] == 0
    assert result["candidate_verified"] is False


def test_solver_adapter_math_run_omits_embodied_fields():
    _solver()({"problem": "solve x+1=3", "engine": "ts"})
    for key in ("domain", "task_family", "seed"):
        assert key not in _FakeAgent.captured
