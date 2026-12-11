"""Health + manifest tests for agent-gateway FastAPI app (T3.6.a).

Every AI Council service exposes ``/health/{live,ready,startup}`` —
the k8s / docker-compose probe contract (CLAUDE.md conventions).
agent-gateway is no exception.
"""
from __future__ import annotations

from fastapi.testclient import TestClient


def _client() -> TestClient:
    from agent_gateway.main import create_app

    return TestClient(create_app())


class TestHealthProbes:
    def test_liveness_ok(self) -> None:
        response = _client().get("/health/live")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_readiness_ok(self) -> None:
        response = _client().get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    def test_startup_ok(self) -> None:
        response = _client().get("/health/startup")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


class TestManifest:
    """``/openapi.json`` is the operator-facing self-description."""

    def test_title_identifies_service(self) -> None:
        response = _client().get("/openapi.json")
        assert response.status_code == 200

        manifest = response.json()
        assert "agent" in manifest["info"]["title"].lower()

    def test_health_paths_surfaced(self) -> None:
        manifest = _client().get("/openapi.json").json()
        paths = manifest["paths"]

        assert "/health/live" in paths
        assert "/health/ready" in paths
        assert "/health/startup" in paths
