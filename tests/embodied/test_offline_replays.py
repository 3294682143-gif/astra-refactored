"""P2 review fix: offline replay archives are real, chained and verifiable."""
from __future__ import annotations

import json
from pathlib import Path

from run_demo import verify_archive

REPLAY_DIR = Path("python/astra_web/replay_data")


def test_three_real_archives_exist_and_solved():
    for task_id in ("stack_s0", "align_s3", "solve_eq_s0"):
        path = REPLAY_DIR / f"{task_id}.json"
        assert path.is_file(), f"missing replay archive {task_id}"
        archive = json.loads(path.read_text(encoding="utf-8"))
        assert archive["schema"] == "zygos-embodied-replay-v1"
        assert archive["result"]["status"] == "SOLVED"
        assert len(archive["events"]) > 5
        assert archive["chain_head"]


def test_archive_chain_is_tamper_evident():
    for task_id in ("stack_s0", "align_s3", "solve_eq_s0"):
        # verify_archive recomputes every __chain link; tampering raises.
        verify_archive(REPLAY_DIR / f"{task_id}.json")


def test_tampered_archive_is_rejected(tmp_path):
    import shutil

    source = REPLAY_DIR / "stack_s0.json"
    target = tmp_path / "stack_s0.json"
    shutil.copy(source, target)
    archive = json.loads(target.read_text(encoding="utf-8"))
    archive["events"][3]["data"]["solved"] = True  # 篡改一个事件数据
    target.write_text(json.dumps(archive), encoding="utf-8")
    import pytest

    with pytest.raises(ValueError, match="校验失败|不一致"):
        verify_archive(target)
