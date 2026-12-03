"""Phase 3 offline tests: embodied executor, AgentArts runtime, Host bridge,
multimodal MaaS adapter, RAG corpus builder and evaluation exporter."""
from __future__ import annotations

import hashlib
import json

import pytest

from python.astra_agentarts import eval_exporter, rag_corpus_builder
from python.astra_agentarts.embodied_executor import EmbodiedExecutor
from python.astra_agentarts.maas_client import (
    MaasPlanner,
    PlannerNotConfigured,
    assemble_multimodal_messages,
    extract_chat_text,
    resolve_image_ref,
)
from python.astra_agentarts.runtime_app import solve_message, to_response
from python.astra_bridge.embodied_host_bridge import EmbodiedHostBridge
from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService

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


class ScriptedPlanner:
    def __init__(self, executor_script, r0="VERDICT: PASS"):
        self.script = list(executor_script)
        self.r0 = r0
        self.roles = []

    def generate(self, *, role, prompt, context, image_refs=()):
        self.roles.append(role)
        if role == "executor":
            return self.script.pop(0) if len(self.script) > 1 else self.script[0]
        revision = (context or {}).get("revision", 0)
        return self.r0(role, revision) if callable(self.r0) else self.r0


def success_script():
    return [
        json.dumps({"action": "cell", "code": POLICY_SETUP}),
        json.dumps({"action": "cell", "code": "pick_place('red block', (0.0, 0.05, 0.785))"}),
        json.dumps({"action": "cell", "code": "pick_place('yellow block', (0.0, 0.05, 0.825))"}),
        json.dumps({"action": "cell", "code": "pick_place('blue block', (0.0, 0.05, 0.865))"}),
        json.dumps({"action": "cell", "code": "robo.home('both')"}),
        json.dumps({"action": "finish"}),
    ]


def test_full_episode_solved_with_rsi_distill(tmp_path, monkeypatch):
    from python.astra_embodied import rsi_distiller

    monkeypatch.setattr(rsi_distiller, "SKILLS_DIR", tmp_path / "rsi_skills")
    planner = ScriptedPlanner(success_script())
    executor = EmbodiedExecutor(planner=planner, distill_on_success=True)
    result = executor.solve("stack the blocks", session_id="p3-full", task_family="stack_blocks", seed=0)
    assert result.status == "SOLVED", result.events
    assert result.open_obligations == []
    assert result.cells == 5
    assert result.r0_revisions == 0
    assert result.distill and result.distill["admitted"]
    kinds = [event["kind"] for event in result.events]
    for kind in ("CONTRACT", "R0_REVIEW", "PYTHON_CELL", "MOTION_RECEIPT", "RSI_DISTILL", "FINAL"):
        assert kind in kinds
    executor.service.close()


def test_r0_revision_then_pass():
    planner = ScriptedPlanner(success_script(), r0=lambda role, rev: (
        "VERDICT: ISSUES\npitch 90 collides" if role == "KINEMATIC_SAFETY" and rev == 0 else "VERDICT: PASS"))
    executor = EmbodiedExecutor(planner=planner)
    result = executor.solve("stack the blocks", session_id="p3-r0", seed=0)
    assert result.r0_revisions == 1
    assert result.status == "SOLVED"
    executor.service.close()


def test_r0_unresolved_means_zero_execution():
    planner = ScriptedPlanner(success_script(), r0="VERDICT: ISSUES\nunsafe plan")
    executor = EmbodiedExecutor(planner=planner)
    result = executor.solve("stack the blocks", session_id="p3-block", seed=0)
    assert result.status == "WITHHELD"
    assert result.cells == 0
    executor.service.close()


def test_finish_without_work_is_withheld():
    planner = ScriptedPlanner([json.dumps({"action": "finish"})])
    executor = EmbodiedExecutor(planner=planner)
    result = executor.solve("stack the blocks", session_id="p3-idle", seed=0)
    assert result.status == "WITHHELD"
    assert result.open_obligations
    executor.service.close()


def test_outcome_unknown_latches_without_replay():
    service = ZygosEmbodiedMcpService()
    original = service.call

    def fake_call(name, args):
        if name == "embodied_python_cell":
            return {"outcome": "OUTCOME_UNKNOWN", "stdout": "", "stderr": "", "exception": None,
                    "refused": None, "sandbox_flags": [], "primitive_calls": 0, "env_steps": 0, "solved": False}
        return original(name, args)

    service.call = fake_call
    executor = EmbodiedExecutor(service=service, planner=ScriptedPlanner(success_script()))
    result = executor.solve("stack the blocks", session_id="p3-unknown", seed=0)
    assert result.outcome_unknown is True
    assert result.cells == 1
    assert result.status == "WITHHELD"
    service.close()


def test_identical_repair_rejected_before_execution():
    planner = ScriptedPlanner([
        json.dumps({"action": "precheck", "arm": "left", "target_xyz": [0.0, 0.0, 0.55], "pitch": 90}),
        json.dumps({"action": "cell", "code": "x=1", "repair": {"witness": "ik_error@wp3", "changedVariables": []}}),
        json.dumps({"action": "finish"}),
    ])
    executor = EmbodiedExecutor(planner=planner)
    result = executor.solve("insert the peg", session_id="p3-repair", seed=0)
    repairs = [event for event in result.events if event["kind"] == "REPAIR"]
    assert repairs and repairs[0]["admitted"] is False
    assert result.cells == 0
    assert "IK_UNREACHABLE" in result.defects
    executor.service.close()


def test_runtime_solve_message_and_response_mapping():
    planner = ScriptedPlanner([json.dumps({"action": "finish"})])
    result = solve_message("stack the blocks", planner=planner, seed=1)
    payload = to_response(result)
    assert payload["run_status"] == "WITHHELD"
    assert payload["strict_acceptance"] == "NOT_PERFORMED"
    assert "events" in payload and payload["events"]


def test_maas_planner_requires_configuration():
    with pytest.raises(PlannerNotConfigured):
        MaasPlanner().generate(role="executor", prompt="p", context={})


def test_multimodal_message_assembly_and_hash_verification(tmp_path):
    import io
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(buffer, format="PNG")
    data = buffer.getvalue()
    (tmp_path / "frame-1.png").write_bytes(data)
    ref = {"frameId": "frame-1", "camera": "cam_head",
           "sha256": hashlib.sha256(data).hexdigest(), "resolution": "low"}
    messages = assemble_multimodal_messages("prompt", {"task": "stack"}, [ref], images_root=tmp_path)
    content = messages[1]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    with pytest.raises(ValueError):
        resolve_image_ref({**ref, "sha256": "0" * 64}, tmp_path)
    with pytest.raises(PermissionError):
        resolve_image_ref({"frameId": "../escape", "sha256": ""}, tmp_path)


def test_extract_chat_text_tolerates_response_shapes():
    assert extract_chat_text("plain") == "plain"
    assert extract_chat_text({"content": "body"}) == "body"
    assert extract_chat_text({"choices": [{"message": {"content": "choice"}}]}) == "choice"
    assert extract_chat_text({"choices": [{"message": {"content": [{"text": "a"}, {"text": "b"}]}}]}) == "ab"


def test_host_bridge_dispatch_and_param_adaptation():
    bridge = EmbodiedHostBridge()
    outcome = bridge.handle("embodied.kinematic_precheck",
                            {"sessionId": "bridge-1", "arm": "left", "target_xyz": [0.0, 0.0, 0.805], "pitch": 45})
    assert outcome["reachable"] is True
    assert outcome["evidence_tier"] == "EXACT_KINEMATIC"
    with pytest.raises(ValueError):
        bridge.handle("embodied.delete_everything", {})
    bridge.close()


def test_rag_corpus_slicing_and_export(tmp_path):
    from pathlib import Path

    knowledge = Path("python/astra_embodied/knowledge")
    skills = Path("python/astra_embodied/rsi_skills")
    slices = rag_corpus_builder.build_corpus(knowledge, skills)
    sections = {item["section"] for item in slices}
    for expected in ("conditions", "procedure", "misuse", "verificationBoundary"):
        assert expected in sections
    manuals = {item["source"] for item in slices if not item["id"].startswith("rsi:")}
    assert len(manuals) == 4
    assert len(slices) >= 20
    manifest = rag_corpus_builder.export_corpus(tmp_path / "corpus", knowledge, skills)
    assert manifest["slices"] == len(slices)
    assert (tmp_path / "corpus" / "slices.jsonl").is_file()
    skipped = rag_corpus_builder.upload_to_obs(tmp_path / "corpus", bucket="obs-zygos-embodied-kb")
    assert skipped["uploaded"] is False  # no OBS SDK/credentials in this environment


def test_eval_exporter_golden_dataset_and_metrics(tmp_path):
    golden = eval_exporter.load_golden_dataset("datasets/embodied_benchmark_v1.jsonl")
    assert len(golden) == 18
    runs = [
        {"status": "SOLVED", "success": True, "cells": 5, "prechecks": 3, "r0_revisions": 0,
         "outcome_unknown": False, "open_obligations": []},
        {"status": "WITHHELD", "success": False, "cells": 2, "prechecks": 1, "r0_revisions": 1,
         "outcome_unknown": True, "open_obligations": ["ARMS_HOMED"]},
    ]
    metrics = eval_exporter.export_evaluation(runs, tmp_path / "eval.json")
    assert metrics["result_layer"]["success_rate"] == 0.5
    assert metrics["result_layer"]["withheld_rate"] == 0.5
    assert metrics["trust_layer"]["outcome_unknown_runs"] == 1
    assert metrics["trust_layer"]["honest_delivery_consistent"] is True
    assert (tmp_path / "eval.json").is_file()
