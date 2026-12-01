"""Build AgentArts RAG slices from knowledge manuals and RSI skill cards.

Zygos four-part slicing: every manual is split by conditions / procedure /
misuse / verificationBoundary into fine-grained slices tagged with the six
physical features, ready for OBS import + hybrid retrieval + Re-rank.  OBS
upload is optional and explicitly skipped when the SDK/credentials are absent.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

SECTION_HEADS = {
    "适用条件": "conditions",
    "标准操作规程": "procedure",
    "典型误用负例": "misuse",
    "验证边界": "verificationBoundary",
}

FEATURE_TAGS = {
    "dualArmCoord": ["双臂", "dual", "both arms"],
    "precisionInsertion": ["插装", "精密", "insert", "peg", "slot"],
    "articulatedOrPush": ["推", "push", "抽屉", "drawer"],
    "multiTargetLongHorizon": ["长程", "分拣", "organize", "multi", "复位", "叠塔"],
    "occlusionOrAmbiguity": ["遮挡", "歧义", "occlusion", "ambiguous"],
    "mathLogicHybrid": ["方程", "算式", "计数", "质数", "奇偶", "equation", "prime", "parity"],
}


def _feature_tags(text: str) -> list[str]:
    lowered = text.lower()
    return sorted({tag for tag, words in FEATURE_TAGS.items()
                   if any(word.lower() in lowered for word in words)})


def slice_manual(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    title = next((line.lstrip("# ").strip() for line in text.splitlines()
                  if line.startswith("# ")), path.stem)
    slices: list[dict] = []
    section = "overview"
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            slices.append({
                "id": f"{path.stem}:{section}", "title": title, "section": section,
                "text": body, "source": path.name, "tags": _feature_tags(title + "\n" + body),
                "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            })

    for line in text.splitlines():
        matched = next((name for head, name in SECTION_HEADS.items()
                        if line.startswith("##") and head in line), None)
        if matched:
            flush()
            section = matched
            buffer = []
        else:
            buffer.append(line)
    flush()
    return slices


def build_corpus(knowledge_dir, skills_dir=None) -> list[dict]:
    slices: list[dict] = []
    for manual in sorted(Path(knowledge_dir).glob("*.md")):
        slices.extend(slice_manual(manual))
    if skills_dir:
        for card in sorted(Path(skills_dir).glob("*.json")):
            meta = json.loads(card.read_text(encoding="utf-8"))
            slices.append({
                "id": f"rsi:{meta.get('skill_name')}",
                "title": f"RSI 技能 {meta.get('skill_name')}",
                "section": "rsi_skill",
                "text": json.dumps(meta, ensure_ascii=False),
                "source": card.name,
                "tags": sorted({"rsi_skill", str(meta.get("task_family", ""))}),
                "sha256": meta.get("skill_sha256", ""),
            })
    return slices


def export_corpus(out_dir, knowledge_dir, skills_dir=None) -> dict:
    slices = build_corpus(knowledge_dir, skills_dir)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "slices.jsonl").open("w", encoding="utf-8") as handle:
        for item in slices:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    manifest = {
        "slices": len(slices),
        "manuals": sorted({s["source"] for s in slices if not s["id"].startswith("rsi:")}),
        "corpus_sha256": hashlib.sha256(
            "\n".join(s["sha256"] for s in slices).encode("utf-8")).hexdigest(),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    return manifest


def upload_to_obs(out_dir, *, bucket: str, prefix: str = "corpus/", obs_client=None) -> dict:
    """Optional OBS upload; never invents credentials or success."""
    if obs_client is None:
        try:
            from obs import ObsClient  # type: ignore
        except ImportError:
            return {"uploaded": False,
                    "reason": "esdk-obs-python 未安装；本地 slices.jsonl 已就绪，可在 AgentArts 知识库手动导入"}
        ak = os.environ.get("HUAWEICLOUD_SDK_AK", "")
        sk = os.environ.get("HUAWEICLOUD_SDK_SK", "")
        region = os.environ.get("HUAWEICLOUD_SDK_REGION", "cn-southwest-2")
        if not ak or not sk:
            return {"uploaded": False, "reason": "未配置 HUAWEICLOUD_SDK_AK/SK；跳过上传"}
        obs_client = ObsClient(access_key_id=ak, secret_access_key=sk,
                               server=f"https://obs.{region}.myhuaweicloud.com")
    uploaded = []
    for path in sorted(Path(out_dir).glob("*")):
        if path.is_file():
            key = f"{prefix}{path.name}"
            obs_client.putContent(bucket, key, path.read_bytes())
            uploaded.append(key)
    return {"uploaded": True, "bucket": bucket, "keys": uploaded}


__all__ = ["build_corpus", "export_corpus", "slice_manual", "upload_to_obs"]
