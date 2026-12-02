#!/usr/bin/env python
"""一键离线回放（R-6 双保险）：免 Key、免网络、免 Node。

读取三份真实 L2/L3 具身运行档案，逐事件校验 SHA-256 链完整性并打印回放
摘要；`--serve` 可选启动本地驾驶舱服务供浏览器查看。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPLAY_DIR = ROOT / "python" / "astra_web" / "replay_data"


def _canonical(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def verify_archive(path: Path) -> dict:
    """逐事件重算链式哈希，任何篡改都会立即暴露。"""
    archive = json.loads(path.read_text(encoding="utf-8"))
    previous = ""
    for event in archive["events"]:
        digest = hashlib.sha256(
            (previous + "|" + event["kind"] + "|" + _canonical(event["data"])).encode("utf-8")
        ).hexdigest()
        if digest != event["__chain"]:
            raise ValueError(f"{path.name}: 事件链在 seq={event['seq']} 处校验失败（疑似篡改）")
        previous = digest
    if archive["chain_head"] != previous:
        raise ValueError(f"{path.name}: 链头与末事件不一致")
    return archive


def main() -> int:
    print("=== Zygos-Embodied 离线回放（免 Key / 免网络 / 免 Node）===")
    archives = sorted(p for p in REPLAY_DIR.glob("*.json") if p.name != "index.json")
    if not archives:
        print("未找到档案，请先运行 python scripts/build_offline_replays.py")
        return 1
    for path in archives:
        archive = verify_archive(path)
        result = archive["result"]
        task = archive["task"]
        print(f"\n[{task['task_id']}] {task['task_family']} seed={task['seed']}")
        print(f"  任务: {task['instruction']}")
        print(f"  状态: {result['status']} · cells={result['cells']} · prechecks={result['prechecks']}"
              f" · R0 修订={result['r0_revisions']} · 未闭合义务={result['open_obligations']}")
        print(f"  事件: {len(archive['events'])} 条 · SHA-256 链校验通过（链头 {archive['chain_head'][:16]}…）")
        if result.get("distill_admitted"):
            print("  RSI 技能蒸馏: 已认证入库")
    print("\n全部档案链校验通过，可离线重放。")
    if "--serve" in sys.argv:
        print("\n启动本地驾驶舱（uvicorn :8000）...")
        import uvicorn
        uvicorn.run("python.astra_web.app:app", host="127.0.0.1", port=8000, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
