"""P0 review fix: R0 verdict parsing must be fail-closed.

Only a fully structured first-line `VERDICT: PASS` approves a plan; every other
reply (empty, natural language, malformed, prefix-polluted) is treated as
ISSUES / unreviewable.  VERDICT: ISSUES drives the bounded revision path.
"""
from __future__ import annotations

import json

from python.astra_agentarts.embodied_executor import _r0_verdict


def test_empty_and_blank_replies_are_not_approved():
    assert _r0_verdict("") == "ISSUES"
    assert _r0_verdict("   \n  \n") == "ISSUES"


def test_plain_natural_language_is_not_approved():
    assert _r0_verdict("这个计划看起来不错，可以执行") == "ISSUES"
    assert _r0_verdict("The plan looks fine to me.") == "ISSUES"
    # 解释性提到 issues 也不放行（非结构化 = 不可审）
    assert _r0_verdict("I found no issues, looks good") == "ISSUES"


def test_only_exact_structured_pass_is_approved():
    assert _r0_verdict("VERDICT: PASS") == "PASS"
    assert _r0_verdict("verdict: pass") == "PASS"  # 大小写规范化
    assert _r0_verdict("  VERDICT: PASS  ") == "PASS"
    # 首行 verdict 之后的附加文本不影响判定
    assert _r0_verdict("VERDICT: PASS\n计划满足全部安全约束。") == "PASS"


def test_prefix_pollution_and_partial_first_line_rejected():
    assert _r0_verdict("OK VERDICT: PASS") == "ISSUES"
    assert _r0_verdict("VERDICT: PASS 但仍有风险") == "ISSUES"
    assert _r0_verdict("VERDICT: PASSIVE") == "ISSUES"
    assert _r0_verdict("VERDICT: PASSED") == "ISSUES"


def test_verdict_issues_drives_revision_path():
    assert _r0_verdict("VERDICT: ISSUES") == "ISSUES"
    assert _r0_verdict("VERDICT: ISSUES\n- 碰桌风险") == "ISSUES"


def test_embodied_executor_feeds_r0_feedback_and_initial_scene_to_revision():
    from python.astra_agentarts.embodied_executor import EmbodiedExecutor, _ROBO_API_REFERENCE

    captured = []

    class FeedbackCheckingPlanner:
        def generate(self, *, role, prompt, context, image_refs=()):
            captured.append((role, prompt, context))
            rev = (context or {}).get("revision", 0)
            if role == "SCENE_GROUNDING" and rev == 0:
                return "VERDICT: ISSUES\nRe-locate red block before stacking yellow."
            if role in ("SCENE_GROUNDING", "KINEMATIC_SAFETY", "SKILL_MCP_COVERAGE"):
                return "VERDICT: PASS"
            if role == "planner":
                return "1. locate -> precheck -> grasp -> verify -> home"
            return '{"action":"unsolved"}'

    executor = EmbodiedExecutor(planner=FeedbackCheckingPlanner(), max_r0_revisions=1)
    result = executor.solve("stack the blocks", session_id="py-r0-fb", task_family="stack_blocks", seed=0)
    executor.service.close()

    planner_calls = [item for item in captured if item[0] == "planner"]
    assert len(planner_calls) == 2
    init_ctx = planner_calls[0][2]
    assert "initial_scene" in init_ctx and len(init_ctx["initial_scene"]) == 3
    assert "layout_contract" in init_ctx

    rev_prompt, rev_ctx = planner_calls[1][1], planner_calls[1][2]
    assert "Re-locate red block before stacking yellow." in rev_ctx["r0_feedback"]["SCENE_GROUNDING"]
    assert "robo.locate" in rev_prompt and _ROBO_API_REFERENCE.splitlines()[0] in rev_prompt
    assert result.r0_revisions == 1


# -- Stage 1: verify -> finish convergence (no verify-spin) + RSI hygiene -----

STACK_CELL = '''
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

pick_place('red block', (0.0, 0.05, 0.785))
pick_place('yellow block', (0.0, 0.05, 0.825))
pick_place('blue block', (0.0, 0.05, 0.865))
robo.home('both')
'''

PROBE_CELL = "loc = robo.locate('red block')\nprint(loc)\nprint(dir(robo))"


class RecordingPlanner:
    """Scripted executor that records every executor-turn context."""

    def __init__(self, script):
        self.script = list(script)
        self.executor_contexts = []

    def generate(self, *, role, prompt, context, image_refs=()):
        if role == "executor":
            self.executor_contexts.append(context)
            return self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return "VERDICT: PASS"


def test_executor_receives_last_verify_and_converges_to_finish():
    from python.astra_agentarts.embodied_executor import EmbodiedExecutor
    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

    planner = RecordingPlanner([
        json.dumps({"action": "cell", "code": STACK_CELL}),
        json.dumps({"action": "verify"}),
        json.dumps({"action": "finish", "status": "success"}),
    ])
    service = ZygosEmbodiedMcpService()
    verify_calls = 0
    original = service.call

    def counting_call(name, args):
        nonlocal verify_calls
        if name == "embodied_verify_scene":
            verify_calls += 1
        return original(name, args)

    service.call = counting_call
    executor = EmbodiedExecutor(service=service, planner=planner)
    result = executor.solve("stack the blocks", session_id="r0-last-verify", seed=0)
    assert result.status == "SOLVED", result.events
    # Exactly one model-issued verify plus the finish-time authoritative re-check;
    # no 43x verify spin (the model saw last_verify and converged to finish).
    assert verify_calls == 2
    final_context = planner.executor_contexts[-1]
    assert final_context["last_verify"]["solved"] is True
    assert final_context["last_verify"]["open_obligations"] == []
    assert final_context["last_verify"]["consecutive_verifies"] == 1
    service.close()


def test_rsi_distiller_strips_probe_only_cells_and_records_provenance(tmp_path, monkeypatch):
    from python.astra_embodied import rsi_distiller
    from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path)
    skill = rsi_distiller.synthesize_skill_code([PROBE_CELL, STACK_CELL])
    assert "dir(" not in skill
    assert "print(" not in skill
    assert "pick_place('red block'" in skill
    assert "robo.locate" in skill  # dynamic perception survives (fresh seeds)

    service = ZygosEmbodiedMcpService()
    session = service.session("rsi-probe", "stack_blocks", 0)
    session.cell_history.extend([PROBE_CELL, STACK_CELL])
    result = rsi_distiller.distill_from_session(service, "rsi-probe", "stack_blocks",
                                                "stack_blocks_test_live", provenance="live_maas_llm")
    assert result["admitted"] is True, result
    assert result["provenance"] == "live_maas_llm"
    assert result["backend_tier"] == "tier1_cpu"
    meta = json.loads((tmp_path / "stack_blocks_test_live.json").read_text(encoding="utf-8"))
    assert meta["provenance"] == "live_maas_llm"
    assert meta["backend_tier"] == "tier1_cpu"

    only_probe = service.session("rsi-probe-only", "stack_blocks", 0)
    only_probe.cell_history.append(PROBE_CELL)
    refused = rsi_distiller.distill_from_session(service, "rsi-probe-only", "stack_blocks",
                                                 "probe_only_skill")
    assert refused["admitted"] is False
    service.close()
