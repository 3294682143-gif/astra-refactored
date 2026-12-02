"""P1 review fix: BFF embodied data endpoints (ablation / skills / RAG corpus).

These endpoints serve the Batch and Assets pages with REAL artifacts only:
the paired-ablation summary, certified RSI skill cards and the RAG corpus
manifest.  Missing artifacts surface honest 404/empty states, never fake data.
"""
from __future__ import annotations

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from python.astra_web.app import (
    embodied_ablation_summary,
    embodied_rag_corpus,
    embodied_skills,
)


def make_client():
    app = Starlette(routes=[
        Route("/api/ablation/embodied", embodied_ablation_summary, methods=["GET"]),
        Route("/api/embodied/skills", embodied_skills, methods=["GET"]),
        Route("/api/embodied/rag-corpus", embodied_rag_corpus, methods=["GET"]),
    ])
    return TestClient(app)


def test_ablation_embodied_serves_real_paired_artifact():
    client = make_client()
    response = client.get("/api/ablation/embodied")
    assert response.status_code == 200
    payload = response.json()
    assert payload["pairing"]["valid"] is True
    assert "Baseline-ToolCalling" in payload["configs"]
    assert "Zygos-RSI-Distilled" in payload["configs"]
    assert payload["configs"]["Ablation-NoDAG"]["missed_homing_runs"] > 0


def test_embodied_skills_lists_certified_cards():
    client = make_client()
    response = client.get("/api/embodied/skills")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] >= 1
    names = {card["skill_name"] for card in payload["skills"]}
    assert "stack_blocks_v1" in names
    for card in payload["skills"]:
        assert card["admitted"] is True
        assert card["skill_sha256"]


def test_embodied_rag_corpus_reports_availability_honestly():
    client = make_client()
    response = client.get("/api/embodied/rag-corpus")
    assert response.status_code == 200
    payload = response.json()
    assert "available" in payload
    assert "slice_count" in payload
