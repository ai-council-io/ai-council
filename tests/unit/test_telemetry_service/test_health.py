"""Health endpoint tests for telemetry-service phase 0.B.

In phase 0.B the FastAPI lifespan wires a real async engine pointed at
the configured ``telemetry`` database. ``/health/live`` and
``/health/startup`` remain DB-agnostic and always succeed; ``/health/ready``
now actually pings the database.

These unit tests exercise the engine-less branches only: liveness +
startup, and a readiness path that explicitly unsets the engine so the
test does not depend on a running PostgreSQL. The real DB readiness
path is covered by integration tests (testcontainers).
"""
from __future__ import annotations

from ai_council_telemetry.health import router as health_router
from ai_council_telemetry.health import set_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _app_without_lifespan() -> FastAPI:
    """Build a FastAPI app with just the health router — no DB lifespan."""
    app = FastAPI()
    app.include_router(health_router)
    return app


def test_liveness_returns_ok() -> None:
    app = _app_without_lifespan()
    with TestClient(app) as client:
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_returns_ok_when_engine_not_set() -> None:
    """Engine-less readiness path should report ``ok`` (phase 0.A semantics)."""
    set_engine(None)
    app = _app_without_lifespan()
    with TestClient(app) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_startup_returns_ok() -> None:
    app = _app_without_lifespan()
    with TestClient(app) as client:
        response = client.get("/health/startup")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
