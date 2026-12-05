"""Strict unified AgentLoop local Host protocol helpers for the Python Host.

Reuses the P0 parser/validator primitives; the single normative field
specification is ``packages/protocol/schema/agent-host.schema.json``. Failures
are fixed codes and never carry raw input or a path.
"""

from __future__ import annotations

import copy
import functools
import json
import os
from pathlib import Path
import subprocess

from .p0_protocol import (
    LIMITS,
    ProtocolError,
    assert_supported_schema,
    parse_frame,
    validate_against_schema,
)

__all__ = [
    "AGENT_HOST_VERSION",
    "AGENT_HOST_V14_VERSION",
    "AGENT_HOST_LEGACY_VERSION",
    "AGENT_HOST_MANIFEST_FORMAT",
    "AGENT_HOST_SCHEMA_DIALECT",
    "AGENT_HOST_METHODS",
    "AGENT_HOST_V14_METHODS",
    "AGENT_HOST_LEGACY_METHODS",
    "AGENT_HOST_METHOD_DIRECTION",
    "load_manifest",
    "load_v14_manifest",
    "load_legacy_manifest",
    "validate_manifest",
    "validate_legacy_manifest",
    "parse_frame",
    "payload",
    "classify_method",
    "resolve_node_version",
    "resolve_commit_hash",
]

AGENT_HOST_VERSION = "1.4-unified-math-assets"
AGENT_HOST_V14_VERSION = "1.4-unified-math-assets"
AGENT_HOST_V15_EMBODIED_VERSION = "1.5-embodied-agentarts"
AGENT_HOST_V13_VERSION = "1.3-agent-loop-preview"
AGENT_HOST_LEGACY_VERSION = "1.2-agent-loop-preview"
AGENT_HOST_MANIFEST_FORMAT = "astra-agent-host-manifest-v1"
AGENT_HOST_SCHEMA_DIALECT = "astra-p0-schema-subset-v1"

AGENT_HOST_METHODS = (
    "runtime.initialize",
    "session.solve",
    "session.stop",
    "model.generate",
    "tool.execute",
    "method.catalog",
    "method.load",
    "asset.scoped",
)

AGENT_HOST_V14_METHODS = AGENT_HOST_METHODS + ("math_asset.execute",)

#: v1.5 embodied-agentarts: frozen v1.4 nine methods + seven embodied RPCs.
AGENT_HOST_V15_EMBODIED_METHODS = AGENT_HOST_V14_METHODS + (
    "embodied.observe",
    "embodied.kinematic_precheck",
    "embodied.cell_execute",
    "embodied.verify_scene",
    "embodied.distill_skill",
    "embodied.try_rsi_reuse",
    "embodied.math_asset",
)

AGENT_HOST_LEGACY_METHODS = (
    "runtime.initialize",
    "session.solve",
    "session.stop",
    "model.generate",
    "tool.execute",
)

AGENT_HOST_METHOD_DIRECTION = {
    "runtime.initialize": "host-to-node",
    "session.solve": "host-to-node",
    "session.stop": "host-to-node",
    "model.generate": "node-to-host",
    "tool.execute": "node-to-host",
    "method.catalog": "node-to-host",
    "method.load": "node-to-host",
    "asset.scoped": "node-to-host",
    "math_asset.execute": "node-to-host",
    "embodied.observe": "node-to-host",
    "embodied.kinematic_precheck": "node-to-host",
    "embodied.cell_execute": "node-to-host",
    "embodied.verify_scene": "node-to-host",
    "embodied.distill_skill": "node-to-host",
    "embodied.try_rsi_reuse": "node-to-host",
    "embodied.math_asset": "node-to-host",
}


def _fail(code):
    raise ProtocolError(code)


def _packaged_path(name):
    """Schema shipped beside the Python package in the wheel/release bundle."""
    return Path(__file__).resolve().parent / "release" / "schema" / name


def _source_path(name):
    return Path(__file__).resolve().parents[2] / "packages" / "protocol" / "schema" / name


def _v14_path():
    packaged = _packaged_path("agent-host-v14.schema.json")
    if packaged.is_file():
        return packaged
    return _source_path("agent-host-v14.schema.json")


def _v15_path():
    packaged = _packaged_path("agent-host-v15-embodied.schema.json")
    if packaged.is_file():
        return packaged
    return _source_path("agent-host-v15-embodied.schema.json")


def load_v15_manifest(path=None):
    """Load and cross-check the 1.5 embodied-agentarts manifest."""
    return validate_manifest(_read_manifest(path if path is not None else _v15_path()))


def _default_path():
    return _v14_path()


def _legacy_path():
    packaged = _packaged_path("agent-host.schema.json")
    if packaged.is_file():
        return packaged
    return _source_path("agent-host.schema.json")


def _read_manifest(path):
    if path is None:
        _fail("MANIFEST_INVALID")
    try:
        raw = Path(path).read_bytes()
    except OSError:
        _fail("MANIFEST_INVALID")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        _fail("MANIFEST_INVALID")
    try:
        manifest = json.loads(text)
    except ValueError:
        _fail("MANIFEST_INVALID")
    return manifest


def load_manifest(path=None):
    """Load and cross-check the active Agent Host manifest."""
    return validate_manifest(_read_manifest(path if path is not None else _default_path()))


def load_v14_manifest(path=None):
    """Load and cross-check the active 1.4 Agent Host manifest with math_asset."""
    return validate_manifest(_read_manifest(path if path is not None else _v14_path()))


def load_legacy_manifest(path=None):
    """Load the frozen 1.2 manifest for read-only replay; never live."""
    return validate_legacy_manifest(_read_manifest(path if path is not None else _legacy_path()))


def _same_limits(raw, frames_limit=None):
    if not isinstance(raw, dict):
        return False
    if len(raw) != len(LIMITS):
        return False
    for key, expected in LIMITS.items():
        if key not in raw:
            return False
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        if key == "maxFramesPerSession" and frames_limit is not None:
            expected = frames_limit
        if value != expected:
            return False
    return True


def _validate(raw, version, methods, frames_limit=None):
    if not isinstance(raw, dict):
        _fail("MANIFEST_INVALID")
    if raw.get("format") != AGENT_HOST_MANIFEST_FORMAT:
        _fail("MANIFEST_INVALID")
    if raw.get("schemaDialect") != AGENT_HOST_SCHEMA_DIALECT:
        _fail("MANIFEST_INVALID")
    if raw.get("protocolVersion") != version:
        _fail("VERSION_MISMATCH")
    if not _same_limits(raw.get("limits"), frames_limit):
        _fail("MANIFEST_INVALID")
    envelopes = raw.get("envelopes")
    if not isinstance(envelopes, dict):
        _fail("MANIFEST_INVALID")
    if len(envelopes) != 3:
        _fail("MANIFEST_INVALID")
    for key in ("request", "success", "failure"):
        node = envelopes.get(key)
        if not isinstance(node, dict):
            _fail("MANIFEST_INVALID")
        assert_supported_schema(node)
    declared = raw.get("methods")
    if not isinstance(declared, dict):
        _fail("MANIFEST_INVALID")
    if len(declared) != len(methods):
        _fail("MANIFEST_INVALID")
    for name in declared:
        if name not in methods:
            _fail("MANIFEST_INVALID")
    for name in methods:
        entry = declared.get(name)
        if not isinstance(entry, dict):
            _fail("MANIFEST_INVALID")
        if entry.get("direction") != AGENT_HOST_METHOD_DIRECTION[name]:
            _fail("MANIFEST_INVALID")
        if entry.get("kind") != "request":
            _fail("MANIFEST_INVALID")
        for side in ("params", "result"):
            node = entry.get(side)
            if not isinstance(node, dict):
                _fail("MANIFEST_INVALID")
            assert_supported_schema(node)
    return copy.deepcopy(raw)


def validate_manifest(raw):
    """Validate active manifest (1.5 embodied, 1.4 unified math assets or 1.3 preview)."""
    version = raw.get("protocolVersion") if isinstance(raw, dict) else None
    if version == AGENT_HOST_V13_VERSION:
        return _validate(raw, AGENT_HOST_V13_VERSION, AGENT_HOST_METHODS)
    if version == AGENT_HOST_V15_EMBODIED_VERSION:
        return _validate(raw, AGENT_HOST_V15_EMBODIED_VERSION, AGENT_HOST_V15_EMBODIED_METHODS)
    return _validate(raw, AGENT_HOST_VERSION, AGENT_HOST_V14_METHODS)


def validate_legacy_manifest(raw):
    """Validate the frozen 1.2 manifest for read-only replay only.

    The live frame ceiling grew so full-capability runs can use more than 64
    frames; the frozen 1.2 manifest keeps its pinned 64-frame value and is
    accepted only by this read-only validator.
    """
    return _validate(
        raw, AGENT_HOST_LEGACY_VERSION, AGENT_HOST_LEGACY_METHODS,
        frames_limit=64,
    )


def classify_method(method):
    if method in AGENT_HOST_V15_EMBODIED_METHODS:
        return method
    _fail("UNKNOWN_METHOD")


def payload(manifest, method, side, value, session_id=None):
    """Validate one payload against the manifest node for that method side."""
    methods = manifest.get("methods") if isinstance(manifest, dict) else None
    if not isinstance(methods, dict):
        _fail("MANIFEST_INVALID")
    entry = methods.get(method)
    if not isinstance(entry, dict):
        _fail("UNKNOWN_METHOD")
    node = entry.get(side)
    if not isinstance(node, dict):
        _fail("MANIFEST_INVALID")
    validate_against_schema(value, node)
    if not isinstance(value, dict):
        _fail("FIELD_TYPE")
    declared = manifest.get("protocolVersion")
    if value.get("protocolVersion") != declared:
        _fail("VERSION_MISMATCH")
    if session_id is not None and value.get("sessionId") != session_id:
        _fail("SESSION_MISMATCH")


@functools.lru_cache(maxsize=4)
def resolve_node_version(node_bin: str = "node") -> str:
    """Dynamically probe the Node.js version of the local runtime environment."""
    env_v = os.environ.get("ASTRA_NODE_VERSION")
    if env_v:
        return env_v.strip()
    try:
        proc = subprocess.run([node_bin, "-v"], capture_output=True, text=True, timeout=2, creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
        if proc.returncode == 0:
            v = proc.stdout.strip()
            if v.startswith("v"):
                return v
    except Exception:
        pass
    return "v24.17.0"


@functools.lru_cache(maxsize=1)
def resolve_commit_hash() -> str:
    """Dynamically resolve the git commit hash or manifest commit of the current workspace."""
    env_c = os.environ.get("ASTRA_COMMIT_HASH")
    if env_c and len(env_c.strip()) == 40:
        return env_c.strip().lower()
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=2, creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
        if proc.returncode == 0:
            commit = proc.stdout.strip().lower()
            if len(commit) == 40 and all(c in "0123456789abcdef" for c in commit):
                return commit
    except Exception:
        pass
    try:
        manifest_path = Path(__file__).resolve().parents[2] / "release" / "BUILD_MANIFEST.json"
        if manifest_path.exists():
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            commit = data.get("source", {}).get("commit")
            if commit and len(str(commit)) == 40:
                return str(commit).lower()
    except Exception:
        pass
    return "667a447cad3ee0613840d1703b0857940ddaeb44"
