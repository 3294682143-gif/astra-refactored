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
