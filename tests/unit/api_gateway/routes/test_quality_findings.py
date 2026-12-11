"""Tests for the source-first quality routes (ADR-040): /findings + /analysis-sources.

Both are thin proxies over graph-service domain RPCs (``get_findings`` /
``get_analysis_sources``) that return a JSON payload verbatim, mirroring the
existing ``/smells`` route.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.quality import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response


@dataclass
class _DomainJsonResponse:
    json_payload: str = ""


def _make_app(grpc_pool: object) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool
    app.include_router(router)
    return app


def _make_pool(
    *, findings: dict | None = None, sources: dict | None = None,
    measures: dict | None = None, kinds: dict | None = None,
    problems: dict | None = None,
) -> MagicMock:
    pool = MagicMock()
    graph = AsyncMock()
    graph.get_findings = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(findings or {})))
    graph.get_analysis_sources = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(sources or {})))
    graph.get_measures = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(measures or {})))
    graph.get_problem_kinds = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(kinds or {})))
    graph.get_problems_by_kind = AsyncMock(
        return_value=_DomainJsonResponse(json_payload=json.dumps(problems or {})))
    pool.graph = graph
    return pool


async def _get(app: FastAPI, path: str) -> Response:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.get(path)


# --- /findings -------------------------------------------------------------


@pytest.mark.asyncio()
async def test_findings_returns_payload_grouped_by_source() -> None:
    payload = {
        "findings": [
            {"source": "sonarqube", "severity": "high", "file_path": "a.py", "line": 5},
        ],
        "total": 1,
        "by_source": {"sonarqube": 1},
        "by_severity": {"high": 1},
    }
    app = _make_app(_make_pool(findings=payload))
    resp = await _get(app, "/api/v1/projects/p1/findings")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["by_source"] == {"sonarqube": 1}
    assert data["findings"][0]["source"] == "sonarqube"


@pytest.mark.asyncio()
async def test_findings_are_read_on_the_branch_the_reader_names() -> None:
    """A review finding lives in its branch's overlay, so the list names the line.

    Asserted on the REQUEST the route builds, because the double answers whatever
    it was given: a route that dropped the branch would still return 200.
    """
    pool = _make_pool(findings={"findings": [], "total": 0})
    resp = await _get(
        _make_app(pool),
        "/api/v1/projects/p1/findings?branch=review/block6&repo=repo-1",
    )

    assert resp.status_code == 200
    sent = pool.graph.get_findings.await_args.args[0]
    assert (sent.project_id, sent.branch, sent.repo_id) == ("p1", "review/block6", "repo-1")


async def test_findings_with_no_branch_ask_for_the_base() -> None:
    pool = _make_pool(findings={"findings": [], "total": 0})
    await _get(_make_app(pool), "/api/v1/projects/p1/findings")

    sent = pool.graph.get_findings.await_args.args[0]
    assert (sent.branch, sent.repo_id) == ("", "")


async def test_findings_empty_when_no_external_source() -> None:
    # Optionality: a project with no external findings returns an empty payload.
    app = _make_app(_make_pool(findings={"findings": [], "total": 0,
                                         "by_source": {}, "by_severity": {}}))
    resp = await _get(app, "/api/v1/projects/p1/findings")
    assert resp.status_code == 200
    assert resp.json()["total"] == 0


@pytest.mark.asyncio()
async def test_findings_grpc_unavailable_returns_503() -> None:
    pool = _make_pool()
    pool.graph.get_findings = AsyncMock(side_effect=RuntimeError("no channel"))
    app = _make_app(pool)
    resp = await _get(app, "/api/v1/projects/p1/findings")
    assert resp.status_code == 503


# --- /analysis-sources -----------------------------------------------------


@pytest.mark.asyncio()
async def test_analysis_sources_lists_native_and_external() -> None:
    payload = {
        "sources": [
            {"source_id": "sonarqube", "name": "SonarQube", "kind": "external",
             "finding_count": 491},
            {"source_id": "ai-council", "name": "AI Council", "kind": "native",
             "finding_count": 0},
        ],
        "total": 2,
    }
    app = _make_app(_make_pool(sources=payload))
    resp = await _get(app, "/api/v1/projects/p1/analysis-sources")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    kinds = {s["source_id"]: s["kind"] for s in data["sources"]}
    assert kinds == {"sonarqube": "external", "ai-council": "native"}


@pytest.mark.asyncio()
async def test_analysis_sources_grpc_error_returns_500() -> None:
    pool = _make_pool()
    pool.graph.get_analysis_sources = AsyncMock(side_effect=ValueError("boom"))
    app = _make_app(pool)
    resp = await _get(app, "/api/v1/projects/p1/analysis-sources")
    assert resp.status_code == 500


# --- /measures -------------------------------------------------------------


@pytest.mark.asyncio()
async def test_measures_returns_project_level_by_source() -> None:
    payload = {
        "by_source": {
            "sonarqube": [
                {"metric_key": "coverage", "value": "73.5", "unit": None},
                {"metric_key": "ncloc", "value": "12000", "unit": None},
            ],
        },
        "total": 2,
    }
    app = _make_app(_make_pool(measures=payload))
    resp = await _get(app, "/api/v1/projects/p1/measures")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["by_source"]["sonarqube"][0]["metric_key"] == "coverage"


@pytest.mark.asyncio()
async def test_measures_empty_when_no_external_source() -> None:
    app = _make_app(_make_pool(measures={"by_source": {}, "total": 0}))
    resp = await _get(app, "/api/v1/projects/p1/measures")
    assert resp.status_code == 200
    assert resp.json()["total"] == 0


# --- unified problems (phase 5.1) -----------------------------------------------


@pytest.mark.asyncio()
async def test_problem_kinds_returns_unified_list() -> None:
    payload = {
        "kinds": [
            {"kind": "python:S2068", "source": "sonarqube", "category": "vulnerability", "total": 3},
            {"kind": "god_class", "source": "ai-council", "category": "architecture", "total": 9},
        ],
        "total": 2,
        "by_source": {"sonarqube": 3, "ai-council": 9},
    }
    app = _make_app(_make_pool(kinds=payload))
    resp = await _get(app, "/api/v1/projects/p1/problem-kinds")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert {k["kind"] for k in data["kinds"]} == {"python:S2068", "god_class"}


@pytest.mark.asyncio()
async def test_problems_by_kind_forwards_kind_param() -> None:
    payload = {"kind": "python:S2068", "problems": [{"source": "sonarqube", "severity": "critical"}], "total": 1}
    pool = _make_pool(problems=payload)
    app = _make_app(pool)
    resp = await _get(app, "/api/v1/projects/p1/problems-by-kind?kind=python:S2068")
    assert resp.status_code == 200
    assert resp.json()["kind"] == "python:S2068"
    call = pool.graph.get_problems_by_kind.await_args.args[0]
    assert call.kind == "python:S2068"
    # No page named: graph-service decides the page, from the top.
    assert (call.offset, call.limit) == (0, 0)


@pytest.mark.asyncio()
async def test_problems_by_kind_forwards_the_page() -> None:
    pool = _make_pool(problems={"kind": "python:S7503", "problems": [], "total": 2220})
    app = _make_app(pool)
    resp = await _get(
        app, "/api/v1/projects/p1/problems-by-kind?kind=python:S7503&offset=300&limit=40"
        "&branch=feat/x&repo=r1",
    )
    assert resp.status_code == 200
    call = pool.graph.get_problems_by_kind.await_args.args[0]
    assert (call.project_id, call.kind, call.offset, call.limit) == ("p1", "python:S7503", 300, 40)
    assert (call.branch, call.repo_id) == ("feat/x", "r1")


@pytest.mark.asyncio()
async def test_problems_by_kind_takes_its_page_under_the_gateways_own_dependencies() -> None:
    """Built with `GLOBAL_DEPENDENCIES`, as the gateway builds itself. The bare app above hid a real
    refusal: the unknown-parameter guard read the route's query MODEL as one parameter named `query`
    and answered 400 to every name the route reads (found live 2026-11-17)."""
    from api_gateway.main import GLOBAL_DEPENDENCIES

    pool = _make_pool(problems={"kind": "python:S7503", "problems": [], "total": 2220})
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    app.state.grpc_pool = pool
    app.include_router(router)
    project = "a1000000-0000-4000-8000-000000000001"
    resp = await _get(
        app, f"/api/v1/projects/{project}/problems-by-kind?kind=python:S7503&offset=300&limit=40"
        "&branch=feat/x&repo=r1",
    )
    assert resp.status_code == 200, resp.text
    unknown = await _get(app, f"/api/v1/projects/{project}/problems-by-kind?kind=k&word=x")
    assert unknown.status_code == 400, "the guard must still refuse a name the route does not read"


@pytest.mark.asyncio()
@pytest.mark.parametrize("query", ["offset=-1", "limit=-1", ""])
async def test_problems_by_kind_refuses_a_page_it_cannot_read(query: str) -> None:
    """A negative bound, or no kind at all, is the caller's to fix: 422 before graph-service is asked."""
    pool = _make_pool(problems={})
    app = _make_app(pool)
    path = "/api/v1/projects/p1/problems-by-kind?" + (f"kind=k&{query}" if query else "")
    resp = await _get(app, path)
    assert resp.status_code == 422
    pool.graph.get_problems_by_kind.assert_not_awaited()
