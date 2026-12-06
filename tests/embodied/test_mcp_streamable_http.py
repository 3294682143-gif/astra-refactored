"""Gate-1: full MCP streamableHttp flow (initialize/tools/list/tools/call).

Transport note: this sandbox forbids listening on local TCP ports
("Sandbox Network Error: hit restricted [127.0.0.1]"), so the JSON-RPC flow is
verified through Starlette's TestClient (ASGI-level, no sockets).  The wire
semantics are identical; the uvicorn TCP smoke test runs in cloud/CI hosts
where local ports are allowed (ArmMcpServer remains the production entry).
"""
from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from python.astra_embodied import rsi_distiller
from python.astra_embodied.mcp_server import ZygosEmbodiedMcpService, create_asgi_app


@pytest.fixture(scope="function")
def server():
    # Function-scoped isolation: a shared TestClient/anyio portal across tests
    # proved flaky on Windows (intermittent whole-file failures); a fresh
    # service + client per test removes the shared event-loop state.
    service = ZygosEmbodiedMcpService()
    client = TestClient(create_asgi_app(service))
    yield client
    service.close()


def rpc(server, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    response = server.post("/mcp/", json=body, headers={"Accept": "application/json"})
    assert response.is_success, response.text
    return response.json()


def call_tool(server, name, arguments):
    payload = rpc(server, "tools/call", {"name": name, "arguments": arguments})
    result = payload["result"]
    text = next(block["text"] for block in result["content"] if block["type"] == "text")
    return json.loads(text)


def test_initialize_and_tools_list(server):
    init = rpc(server, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                      "clientInfo": {"name": "t", "version": "0"}})
    assert init["result"]["serverInfo"]["name"] == "zygos-embodied"
    tools = rpc(server, "tools/list")["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert names == {"embodied_observe", "embodied_kinematic_precheck", "embodied_python_cell",
                     "embodied_verify_scene", "embodied_distill_skill", "embodied_try_rsi_reuse",
                     "embodied_finish", "zygos_math_asset"}
    for tool in tools:
        assert "inputSchema" in tool
        assert tool["_meta"]["cacheable"] is (tool["name"] in {
            "embodied_observe", "embodied_kinematic_precheck", "zygos_math_asset"})


def test_observe_exposes_authoritative_task_instruction(server):
    outcome = call_tool(server, "embodied_observe", {
        "session_id": "observe-equation", "task_family": "solve_equation", "seed": 0,
        "include_images": False,
    })
    instruction = outcome["task_instruction"]
    assert " + ? = " in instruction
    assert instruction.endswith(": place the answer digit in the slot")
    assert "solve_equation (seed" not in instruction
    assert "equation" not in outcome


def test_math_asset_exact_linear(server):
    outcome = call_tool(server, "zygos_math_asset",
                        {"asset_id": "solve_linear", "input": {"a": 3, "b": 5, "c": 20}})
    assert outcome["answer"]["x_int"] == 5
    assert outcome["evidence_tier"] == "EXACT_FOR_INPUT"


def test_precheck_cache_and_unreachable(server):
    args = {"arm": "left", "target_xyz": [0.0, 0.0, 0.805], "pitch": 45}
    first = call_tool(server, "embodied_kinematic_precheck", args)
    assert first["reachable"] and not first["cache_hit"]
    assert first["evidence_tier"] == "EXACT_KINEMATIC"
    second = call_tool(server, "embodied_kinematic_precheck", args)
    assert second["cache_hit"]
    bad = call_tool(server, "embodied_kinematic_precheck",
                    {"arm": "left", "target_xyz": [0.0, 0.0, 0.55], "pitch": 90})
    assert not bad["reachable"]


def test_cell_escape_refused_via_mcp(server):
    outcome = call_tool(server, "embodied_python_cell", {"session_id": "escape", "code": "import os"})
    assert outcome["refused"] == "SANDBOX_DENIED_IMPORT"


def test_finish_withheld_when_obligations_open(server):
    outcome = call_tool(server, "embodied_finish",
                        {"session_id": "idle", "status": "success", "summary": "claims done"})
    assert not outcome["accepted"]
    assert outcome["final_status"] == "WITHHELD"
    assert outcome["open_obligations"]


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


def test_full_episode_verify_finish_and_rsi_distill(server):
    sid = "episode-1"
    outcome = call_tool(server, "embodied_python_cell", {"session_id": sid, "code": POLICY_SETUP})
    assert outcome["exception"] is None, outcome
    for text, z in (("red block", 0.785), ("yellow block", 0.825), ("blue block", 0.865)):
        code = f"pick_place({text!r}, (0.0, 0.05, {z}))"
        outcome = call_tool(server, "embodied_python_cell", {"session_id": sid, "code": code})
        assert outcome["exception"] is None, outcome
    outcome = call_tool(server, "embodied_python_cell", {"session_id": sid, "code": "robo.home('both')"})
    assert outcome["solved"]
    verify = call_tool(server, "embodied_verify_scene", {"session_id": sid})
    assert verify["open_obligations"] == [], verify
    final = call_tool(server, "embodied_finish", {"session_id": sid, "status": "success", "summary": "stacked"})
    assert final["accepted"] and final["final_status"] == "SOLVED"
    distill = call_tool(server, "embodied_distill_skill",
                        {"session_id": sid, "task_family": "stack_blocks", "skill_name": "stack_blocks_v1"})
    assert distill["seed_regression"]["pass"] >= 2, distill
    assert distill["admitted"]
    assert (rsi_distiller.SKILLS_DIR / "stack_blocks_v1.py").is_file()
    assert (rsi_distiller.SKILLS_DIR / "stack_blocks_v1.json").is_file()


def test_cell_exposes_latest_real_gripper_state(server):
    sid = "gripper-state"
    code = POLICY_SETUP + '''
loc = robo.locate("red block")
c = list(loc.center_xyz)
robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
robo.move_to(c, arm="left", pitch=45, path="direct")
g = robo.set_gripper("left", "close")
assert g.holding == "red block"
'''
    grasped = call_tool(server, "embodied_python_cell", {"session_id": sid, "code": code})
    assert grasped["exception"] is None, grasped
    assert grasped["stdout"] == "", "snapshot must not depend on model print output"
    assert len(grasped["tcp"]["left"]) == 3
    assert grasped["holding"]["left"] == "red block"
    assert [item["tool"] for item in grasped["last_primitives"]] == [
        "locate", "move_to", "move_to", "set_gripper",
    ]
    assert grasped["last_primitives"][-1]["summary"]["holding"] == "red block"
    assert grasped["gripper_state"]["left"]["holding"] == "red block"
    assert grasped["gripper_state"]["left"]["width_m"] > 0
    assert [op["tool"] for op in grasped["operations"]] == [
        "locate", "move_to", "move_to", "set_gripper",
    ]
    assert grasped["operations"][-1]["kwargs"]["arm"] == "left"
    assert grasped["operations"][-1]["summary"]["holding"] == "red block"
    assert grasped["operations_truncated"] is False
    released = call_tool(
        server, "embodied_python_cell",
        {"session_id": sid, "code": "robo.set_gripper('left', 'open')"},
    )
    assert released["exception"] is None, released
    assert released["gripper_state"]["left"]["holding"] is None
