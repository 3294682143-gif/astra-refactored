"""Phase 5: read-only embodied camera-frame endpoint tests (L3 safe join)."""
from __future__ import annotations

import io

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from python.astra_web.app import get_run_frame
from python.astra_web.storage import Store


@pytest.fixture
def client(tmp_path):
    store = Store(tmp_path)
    frames = tmp_path / "runs" / "run-1" / "frames"
    frames.mkdir(parents=True)
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), (0, 128, 255)).save(buffer, format="PNG")
    (frames / "cam_head_0.png").write_bytes(buffer.getvalue())
    app = Starlette(routes=[Route("/api/runs/{run_id}/frames/{frame_id}", get_run_frame, methods=["GET"])])
    app.state.store = store
    return TestClient(app)


def test_frame_served_as_png(client):
    response = client.get("/api/runs/run-1/frames/cam_head_0")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content[:4] == b"\x89PNG"


def test_frame_missing_returns_404(client):
    response = client.get("/api/runs/run-1/frames/cam_head_99")
    assert response.status_code == 404


def test_frame_id_rejects_path_segments(client):
    response = client.get("/api/runs/run-1/frames/..%2F..%2Fsecret")
    assert response.status_code in {400, 404}
    assert response.status_code != 200


def test_run_id_rejects_path_segments(client):
    response = client.get("/api/runs/..%2Fetc/frames/cam_head_0")
    assert response.status_code in {400, 404}
