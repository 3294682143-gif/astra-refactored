"""Tests for the embodied SSOT, digest lock and generated views."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_embodied_ssot_generates_and_freezes():
    result = subprocess.run([sys.executable, "scripts/build_embodied_assets.py"],
                            cwd=ROOT, check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    frozen = subprocess.run([sys.executable, "scripts/check_embodied_assets_frozen.py"],
                            cwd=ROOT, check=False, capture_output=True, text=True)
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr


def test_embodied_ssot_rejects_stateful_cache(tmp_path, monkeypatch):
    import scripts.check_embodied_assets_frozen as checker

    source = json.loads((ROOT / "python/astra_embodied/resources/embodied-assets.json").read_text())
    source["assets"][0]["stateful"] = True
    source["assets"][0]["cacheable"] = True
    target = tmp_path / "embodied-assets.json"
    target.write_text(json.dumps(source))
    monkeypatch.setattr(checker, "SOURCE", target)
    assert checker.main() == 1


@pytest.mark.parametrize("name", ["embodied-assets.ts", "embodied_assets.py"])
def test_generated_views_exist(name):
    path = (ROOT / "packages/protocol/src/generated" if name.endswith(".ts")
            else ROOT / "python/astra_embodied/generated") / name
    assert path.is_file() and path.stat().st_size > 1000
