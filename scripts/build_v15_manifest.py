#!/usr/bin/env python
"""Generate agent-host-v15-embodied.schema.json from the frozen v1.4 manifest.

The v1.4 nine methods stay byte-identical; five embodied.* RPCs are appended
with node-to-host direction, request kind and their param/result contracts.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V15 = "1.5-embodied-agentarts"


def embodied_method(extra_props=None, required_extra=None):
    props = {
        "protocolVersion": {"type": "string", "const": V15},
        "sessionId": {"type": "string", "minLength": 1, "maxLength": 128},
    }
    if extra_props:
        props.update(extra_props)
    return {
        "direction": "node-to-host",
        "kind": "request",
        "params": {
            "type": "object",
            "required": ["protocolVersion", "sessionId"] + (required_extra or []),
            "properties": props,
        },
        "result": {"type": "object"},
    }


def main() -> int:
    source = ROOT / "packages" / "protocol" / "schema" / "agent-host-v14.schema.json"
    schema = json.loads(source.read_text(encoding="utf-8"))
    schema["protocolVersion"] = V15
    schema["title"] = "Astra unified AgentLoop local Host<->Node protocol manifest (v1.5 embodied-agentarts)"
    schema["description"] = (
        "v1.5 embodied-agentarts: frozen v1.4 nine methods plus five embodied.* RPCs "
        "(observe / kinematic_precheck / cell_execute / verify_scene / distill_skill)."
    )
    methods = schema["methods"]

    # P0 third-round fix: the inherited v1.4 methods must not keep the v1.4
    # protocolVersion.const inside a v1.5 manifest.  Rewrite every
    # `protocolVersion.const` (params AND result) to V15 so the whole manifest
    # is internally consistent; otherwise Python schema validation rejects
    # `runtime.initialize` / `session.solve` / `session.stop` /
    # `model.generate` under v1.5, and Host `_common()` would still emit v1.4
    # frames that v1.5 result schemas reject with VERSION_MISMATCH.
    v14 = "1.4-unified-math-assets"

    def _rewrite(node):
        if isinstance(node, dict):
            if node.get("const") == v14:
                node["const"] = V15
            for value in node.values():
                _rewrite(value)
        elif isinstance(node, list):
            for item in node:
                _rewrite(item)

    _rewrite(methods)

    # P0/P1 third-round: the v1.5 initialize admits the embodied domain tag
    # and the embodied budget knobs so the Node side can construct its
    # EmbodiedBudgetPolicy from validated data.  Numbers stay integers (the
    # protocol validator does not accept `number`).
    init_props = methods["runtime.initialize"]["params"]["properties"]
    init_props["domain"] = {"type": "string", "enum": ["math", "embodied"]}
    init_props["maxCells"] = {"type": "integer", "minimum": 1, "maximum": 40}
    init_props["maxPrechecks"] = {"type": "integer", "minimum": 0, "maximum": 64}

    methods["embodied.observe"] = embodied_method(
        {"cameras": {"type": "array"}, "includeImages": {"type": "boolean"},
         "include_images": {"type": "boolean"}, "taskFamily": {"type": "string"},
         "task_family": {"type": "string"}, "seed": {"type": "integer"}})
    methods["embodied.kinematic_precheck"] = embodied_method(
        {"arm": {"type": "string"}, "target_xyz": {"type": "array"}, "pitch": {"type": "integer"},
         "yaw": {"type": "integer"}, "roll": {"type": "integer"}, "path": {"type": "string"}},
        ["arm", "target_xyz"])
    methods["embodied.cell_execute"] = embodied_method(
        {"code": {"type": "string"}, "taskFamily": {"type": "string"},
         "task_family": {"type": "string"}, "seed": {"type": "integer"},
         "imagesPolicy": {"type": "string"}, "images_policy": {"type": "string"}},
        ["code"])
    methods["embodied.verify_scene"] = embodied_method(
        {"obligationIds": {"type": "array"}, "obligation_ids": {"type": "array"}})
    methods["embodied.distill_skill"] = embodied_method(
        {"taskFamily": {"type": "string"}, "task_family": {"type": "string"},
         "skillName": {"type": "string"}, "skill_name": {"type": "string"}},
        ["skillName"])
    out = ROOT / "packages" / "protocol" / "schema" / "agent-host-v15-embodied.schema.json"
    out.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"written {out.name}: {len(methods)} methods")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
