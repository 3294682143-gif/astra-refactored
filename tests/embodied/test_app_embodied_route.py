"""P1 review fix: the formal AgentArts entry (app.py) now routes embodied tasks
into the embodied executor, while math problems keep the original TS path.

Offline: the embodied planner is injected (scripted), so no live MaaS is needed.
"""
from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock

# agentarts-sdk lives only in the deployment/my-first-agent environment; stub it
# so the pure routing/executor functions in app.py can be imported and tested
# offline without changing the production module.
sys.modules.setdefault("agentarts", MagicMock())
sys.modules.setdefault("agentarts.sdk", MagicMock())

import app as formal_app


class ScriptedPlanner:
    def __init__(self, script, r0="VERDICT: PASS"):
        self.script = list(script)
        self.r0 = r0

    def generate(self, *, role, prompt, context, image_refs=()):
        if role == "executor":
            return self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return self.r0


POLICY_SETUP = '''
def pick_place(text, target):
    loc = robo.locate(text)
    c = list(loc.center_xyz)
    robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
    robo.move_to(c, arm="left", pitch=45, path="direct")
    g = robo.set_gripper("left", "close")
    assert g.holding, text
    robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
    robo.move_to([target[0], target[1], target[2] + 0.10], arm="left", pitch=45, path="direct")
    robo.move_to(list(target), arm="left", pitch=45, path="direct")
    robo.set_gripper("left", "open")
'''


def embodied_payload(task_family="stack_blocks"):
    return {"message": "stack the red, yellow and blue blocks into a tower and home both arms",
            "domain": "embodied", "task_family": task_family, "seed": 0, "rsi_reuse": False}


def test_embodied_payload_is_routed_to_embodied_executor():
    assert formal_app._is_embodied_payload(embodied_payload()) is True
    assert formal_app._is_embodied_payload({"message": "solve x+1=3"}) is False
    assert formal_app._is_embodied_payload({"message": "stack", "task_family": "stack_blocks"}) is True


def test_embodied_route_returns_governance_result_and_honesty_flags(tmp_path, monkeypatch):
    from python.astra_embodied import rsi_distiller

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path / "rsi_skills")
    planner = ScriptedPlanner([
        json.dumps({"action": "cell", "code": POLICY_SETUP}),
        json.dumps({"action": "cell", "code": "pick_place('red block', (0.0, 0.05, 0.785))"}),
        json.dumps({"action": "cell", "code": "pick_place('yellow block', (0.0, 0.05, 0.825))"}),
        json.dumps({"action": "cell", "code": "pick_place('blue block', (0.0, 0.05, 0.865))"}),
        json.dumps({"action": "cell", "code": "robo.home('both')"}),
        json.dumps({"action": "finish"}),
    ])
    result = formal_app._solve_embodied(embodied_payload(), embodied_payload()["message"], planner=planner)
    assert result["status"] == "success"
    response = result["response"]
    assert response["run_status"] == "SOLVED", response.get("events")
    assert response["candidate_verified"] is False
    assert response["strictAcceptance"] == "PERFORMED"
    assert response["cells"] == 5
    assert response["events"], "governance events must reach the formal entry"


def test_embodied_route_withheld_is_honest_not_upgraded():
    planner = ScriptedPlanner([json.dumps({"action": "finish"})])  # no work -> open obligations
    payload = embodied_payload()
    result = formal_app._solve_embodied(payload, payload["message"], planner=planner)
    response = result["response"]
    assert response["run_status"] == "WITHHELD"
    assert response["candidate_verified"] is False
    assert response["strictAcceptance"] == "NOT_PERFORMED"
    assert response["open_obligations"]
