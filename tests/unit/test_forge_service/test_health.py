"""Health endpoint smoke tests (T1.2, ADR-024)."""
from __future__ import annotations

from fastapi.testclient import TestClient
from forge_service.main import create_app


def test_liveness_ok() -> None:
    client = TestClient(create_app())
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_ok_on_skeleton() -> None:
    client = TestClient(create_app())
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_startup_ok() -> None:
    client = TestClient(create_app())
    response = client.get("/health/startup")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_openapi_exposes_health_probes() -> None:
    client = TestClient(create_app())
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    assert {"/health/live", "/health/ready", "/health/startup"}.issubset(paths.keys())
