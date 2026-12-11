"""Tests for project health score endpoint (thin proxy to graph-service)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.health_score import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@dataclass
class _DomainJsonResponse:
    json_payload: str = ""


def _make_app(grpc_pool: object) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool
    app.include_router(router)
    return app


@pytest.mark.asyncio()
async def test_endpoint_proxies_to_graph_service() -> None:
    """Health score endpoint proxies to graph-service GetHealthScore RPC."""
    pool = MagicMock()
    mock_graph = AsyncMock()
    mock_graph.get_health_score = AsyncMock(
        return_value=_DomainJsonResponse(
            json_payload=json.dumps(_produced("everything measured")),
        ),
    )
    pool.graph = mock_graph
    pool.record_success = MagicMock()
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/health-score")

    assert resp.status_code == 200
    data = resp.json()
    assert data == _produced("everything measured")
    assert data["color"] == "green"
    mock_graph.get_health_score.assert_called_once()


@pytest.mark.asyncio()
async def test_endpoint_circuit_breaker_open() -> None:
    """When circuit breaker is open, returns 503."""
    pool = MagicMock()
    mock_graph = AsyncMock()
    mock_graph.get_health_score = AsyncMock(
        side_effect=RuntimeError("Circuit breaker open for service graph"),
    )
    pool.graph = mock_graph
    pool.record_failure = MagicMock()
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/health-score")

    assert resp.status_code == 503


@pytest.mark.asyncio()
async def test_endpoint_internal_error() -> None:
    """When graph-service fails unexpectedly, returns 500."""
    pool = MagicMock()
    mock_graph = AsyncMock()
    mock_graph.get_health_score = AsyncMock(
        side_effect=Exception("Neo4j connection lost"),
    )
    pool.graph = mock_graph
    pool.record_failure = MagicMock()
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/projects/p1/health-score")

    assert resp.status_code == 500


# ---------------------------------------------------------------------------
# What graph-service actually produces must survive the response model
# ---------------------------------------------------------------------------


def _produced(scenario: str) -> dict:
    """A health payload PRODUCED by graph-service's own computation, not typed here."""
    from graph_service.domain.health_score import CommitCurrency, _compute

    labels = ["p::python_package/a", "p::python_package/b"]
    measured = {"quality_scores": [
        {"attribute": "maintainability", "sub_attribute": "overall", "score": 0.6, "evidence": {}},
        {"attribute": "reliability", "sub_attribute": "overall", "score": 0.9, "evidence": {}},
        {"attribute": "security", "sub_attribute": "overall", "score": None,
         "evidence": {"reason": "no native security analysis"}},
    ]}
    no_measures = {"by_source": {}, "total": 0}
    if scenario == "everything measured":
        clean = {"quality_scores": [
            {"attribute": name, "sub_attribute": "overall", "score": score, "evidence": {}}
            for name, score in (("maintainability", 0.8), ("reliability", 0.9), ("security", 0.7))
        ]}
        return _compute(clean, no_measures, {"labels": labels, "cyclic_groups": []}, 0)
    if scenario == "security not measured":
        return _compute(measured, no_measures, {"labels": labels, "cyclic_groups": []}, 0)
    if scenario == "a rating of another commit decides":
        # Two units, one of them scanned at another commit: provenance carries the letter, the
        # per-unit analyses and current=False — every key of it has to survive the response model.
        rated = {
            "by_source": {"sonarqube": [{"metric_key": "reliability_rating", "value": "5.0", "unit": None}]},
            "total": 1,
            "analyses": {"sonarqube": [
                {"scan_unit": "api", "revision": "aaa", "analyzed_at": "2026-08-21T00:30:00+0000",
                 "pulled_at": "2026-08-21T00:32:40Z"},
                {"scan_unit": "web", "revision": None, "analyzed_at": None, "pulled_at": None},
            ]},
        }
        return _compute(
            measured, rated, {"labels": labels, "cyclic_groups": []}, 9,
            CommitCurrency({"api": "bbb", "web": "ccc"}, 7),
        )
    if scenario == "a rating that names no commit":
        unknown = {
            "by_source": {"sonarqube": [{"metric_key": "security_rating", "value": "5.0", "unit": None}]},
            "total": 1,
            "analyses": {"sonarqube": [
                {"scan_unit": "", "revision": None, "analyzed_at": None, "pulled_at": "2026-08-21T00:32:40Z"},
            ]},
        }
        return _compute(measured, unknown, {"labels": labels, "cyclic_groups": []}, 0, CommitCurrency({}))
    return _compute({"quality_scores": []}, no_measures, {"labels": [], "cyclic_groups": []}, 0)


@pytest.mark.asyncio()
@pytest.mark.parametrize("scenario", [
    "security not measured", "nothing measured",
    "a rating of another commit decides", "a rating that names no commit",
])
async def test_an_unmeasured_dimension_reaches_the_client_as_null(scenario: str) -> None:
    """The response model used to require a number in every dimension, so the first project
    with a dimension nothing measured would have answered 500 instead of `null`."""
    payload = _produced(scenario)
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.get_health_score = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(payload)),
    )
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/projects/p1/health-score")

    assert resp.status_code == 200, resp.text
    assert resp.json() == payload
    if scenario == "a rating that names no commit":
        assert resp.json()["provenance"]["security"]["external"]["current"] is None, (
            "unknown must reach the client as null, never as false or true"
        )
    elif scenario != "a rating of another commit decides":
        assert resp.json()["breakdown"]["security"] is None
