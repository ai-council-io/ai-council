"""Tests for drift detection API endpoint (thin proxy)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.drift import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class _DomainJsonResponse:
    json_payload: str = ""


def _make_app(grpc_pool: object) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool
    app.include_router(router)
    return app


def _make_pool(payload: dict[str, object]) -> MagicMock:
    """Mock pool where graph.get_drift returns a JSON payload."""
    pool = MagicMock()
    mock_graph = AsyncMock()
    mock_graph.get_drift = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(payload)),
    )
    pool.graph = mock_graph
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return pool


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_get_drift_returns_violations() -> None:
    """Drift endpoint proxies violations, allowed deps, and stats from graph-service."""
    payload = {
        "violations": [
            {
                "source_group": "UI",
                "target_group": "DB",
                "source_layer": 1,
                "target_layer": 3,
                "evidence": ["import db in ui"],
            },
        ],
        "allowed": [
            {"source_group": "Service", "target_group": "DB"},
            {"source_group": "UI", "target_group": "Service"},
        ],
        "stats": {
            "total_groups": 4,
            "total_violations": 1,
            "total_allowed": 2,
            "compliance_percentage": 66.67,
        },
    }

    pool = _make_pool(payload)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/drift")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["violations"]) == 1
    assert data["violations"][0]["source_group"] == "UI"
    assert data["violations"][0]["target_group"] == "DB"
    assert data["violations"][0]["evidence"] == ["import db in ui"]
    assert len(data["allowed"]) == 2
    assert data["stats"]["total_groups"] == 4
    assert data["stats"]["total_violations"] == 1
    assert data["stats"]["total_allowed"] == 2


@pytest.mark.asyncio()
async def test_get_drift_empty_project() -> None:
    """Drift endpoint returns empty results for a project with no arch groups."""
    payload = {
        "violations": [],
        "allowed": [],
        "stats": {
            "total_groups": 0,
            "total_violations": 0,
            "total_allowed": 0,
            "compliance_percentage": 100.0,
        },
    }

    pool = _make_pool(payload)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/drift")

    assert resp.status_code == 200
    data = resp.json()
    assert data["violations"] == []
    assert data["allowed"] == []
    assert data["stats"]["total_groups"] == 0


@pytest.mark.asyncio()
async def test_get_drift_full_compliance() -> None:
    """Full compliance: all deps are allowed, no violations."""
    payload = {
        "violations": [],
        "allowed": [
            {"source_group": "A", "target_group": "B"},
        ],
        "stats": {
            "total_groups": 3,
            "total_violations": 0,
            "total_allowed": 1,
            "compliance_percentage": 100.0,
        },
    }

    pool = _make_pool(payload)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/drift")

    assert resp.status_code == 200
    data = resp.json()
    assert data["stats"]["compliance_percentage"] == 100.0
    assert data["stats"]["total_violations"] == 0
    assert data["stats"]["total_allowed"] == 1


@pytest.mark.asyncio()
async def test_compliance_percentage_calculation() -> None:
    """Verify compliance percentage is passed through from graph-service."""
    payload = {
        "violations": [
            {"source_group": "A", "target_group": "C"},
            {"source_group": "B", "target_group": "C"},
        ],
        "allowed": [
            {"source_group": "A", "target_group": "B"},
            {"source_group": "B", "target_group": "D"},
            {"source_group": "C", "target_group": "D"},
        ],
        "stats": {
            "total_groups": 4,
            "total_violations": 2,
            "total_allowed": 3,
            "compliance_percentage": 60.0,
        },
    }

    pool = _make_pool(payload)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/drift")

    assert resp.status_code == 200
    data = resp.json()
    assert data["stats"]["compliance_percentage"] == 60.0
    assert data["stats"]["total_violations"] == 2
    assert data["stats"]["total_allowed"] == 3


@pytest.mark.asyncio()
async def test_get_drift_circuit_breaker_open() -> None:
    """When circuit breaker is open, returns 503."""
    pool = MagicMock()
    mock_graph = AsyncMock()
    mock_graph.get_drift = AsyncMock(
        side_effect=RuntimeError("Circuit breaker open for service graph")
    )
    pool.graph = mock_graph
    pool.record_failure = MagicMock()
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/drift")

    assert resp.status_code == 503
