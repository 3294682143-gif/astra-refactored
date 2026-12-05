#!/usr/bin/env python
"""Fail closed when the embodied SSOT or its generated views drift."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "python/astra_embodied/resources/embodied-assets.json"
TS_OUT = ROOT / "packages/protocol/src/generated/embodied-assets.ts"
PY_OUT = ROOT / "python/astra_embodied/generated/embodied_assets.py"
REQUIRED = {"embodied_observe", "embodied_kinematic_precheck", "embodied_python_cell",
            "embodied_verify_scene", "embodied_distill_skill", "embodied_try_rsi_reuse",
            "zygos_math_asset"}


def main() -> int:
    catalog = json.loads(SOURCE.read_text(encoding="utf-8"))
    assets = catalog.get("assets")
    if not isinstance(assets, list) or not assets:
        print("FAIL: assets must be a non-empty list", file=sys.stderr)
        return 1
    ids = [a.get("assetId") for a in assets]
    if set(ids) != REQUIRED or len(ids) != len(set(ids)):
        print("FAIL: embodied asset ids missing, extra or duplicated", file=sys.stderr)
        return 1
    for asset in assets:
        if asset.get("cacheable") is True and asset.get("stateful") is True:
            print(f"FAIL: stateful asset {asset['assetId']} is cacheable (R-3)", file=sys.stderr)
            return 1
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    for path in (TS_OUT, PY_OUT):
        if digest not in path.read_text(encoding="utf-8"):
            print(f"FAIL: {path.name} does not carry the current SHA-256 lock", file=sys.stderr)
            return 1
    result = subprocess.run([sys.executable, "scripts/build_embodied_assets.py", "--check"],
                            cwd=ROOT, check=False)
    if result.returncode != 0:
        return result.returncode
    print("OK: embodied SSOT frozen, seven tools locked, generated views byte-identical")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
