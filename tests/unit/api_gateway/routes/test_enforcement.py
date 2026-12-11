"""Tests for enforcement REST endpoints (brief-me-on, check-conventions, find-similar)."""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    ArchContext,
    BriefMeOnResponse,
    ConventionItem,
    KnowledgeItem,
)
from api_gateway.routes.enforcement import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@dataclass
class _Project:
    id: str = "test-proj"
    owner_id: str = "owner-x"
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _make_app(
    grpc_pool: object, *, user_role: str = "admin", company_id: str = "co-1",
) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        # ADR-041 phase 3.3.c: the enforcement handlers gate body-supplied project_id
        # via ``enforce_project_permission``. Default to a platform admin so the
        # existing happy-path tests bypass the permission check; isolation tests
        # override the role/company.
        request.state.user_id = "caller-1"
        request.state.user_role = user_role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app


def _make_pool(*, project_company: str = "co-1") -> MagicMock:
    pool = MagicMock()
    mock_rag = AsyncMock()
    pool.rag = mock_rag
    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(
        return_value=_GetProjectResp(project=_Project(company_id=project_company)),
    )
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return pool


def _fake_brief_response() -> BriefMeOnResponse:
    """rag-service's answer as the real proto message, not a mock: a mock answers every field the
    gateway reads with another mock, so a field added to the brief (`target_file`, 2026-10-27) broke
    this test instead of being carried with its wire default."""
    return BriefMeOnResponse(
        target_fqn="proj::mod",
        target_type="PythonModule",
        target_file="proj/mod.py",
        arch_context=ArchContext(arch_group="core", layer="", bounded_context="layered"),
        knowledge=[KnowledgeItem(
            fqn="k::1", type="decision", title="Use gRPC", content="Chose gRPC",
            created_at="2026-01-01",
        )],
        conventions=[ConventionItem(
            fqn="c::tdd", name="tdd", description="Write tests first", severity="must",
            category="code",
        )],
    )


def _fake_check_response() -> MagicMock:
    resp = MagicMock()

    result = MagicMock()
    result.path = "config.py"
    result.resolved_fqn = "proj::config"

    conv = MagicMock()
    conv.fqn = "c::no-god"
    conv.name = "no-god-service"
    conv.description = "No god service"
    conv.severity = "must"
    conv.category = "architecture"
    result.conventions = [conv]
    result.recent_violations = []
    result.positive_examples = []
    resp.results = [result]

    resp.warnings = []
    return resp


def _fake_find_response() -> MagicMock:
    resp = MagicMock()
    item = MagicMock()
    item.fqn = "proj::cls_a"
    item.name = "A"
    item.node_type = "Class"
    item.file_path = "a.py"
    item.start_line = 10
    item.snippet = "class A: ..."
    item.score = 0.9
    item.patterns = []
    item.knowledge = []
    resp.results = [item]
    resp.total_searched = 50
    return resp


# ---------------------------------------------------------------------------
# POST /api/v1/brief-me-on
# ---------------------------------------------------------------------------

class TestBriefMeOn:
    @pytest.mark.asyncio
    async def test_success(self) -> None:
        pool = _make_pool()
        pool.rag.brief_me_on = AsyncMock(return_value=_fake_brief_response())
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/brief-me-on", json={
                "project_id": "test-proj",
                "target": "main.py",
            })

        assert resp.status_code == 200
        data = resp.json()
        assert data["target_fqn"] == "proj::mod"
        assert data["target_type"] == "PythonModule"
        assert data["target_file"] == "proj/mod.py"
        assert len(data["knowledge"]) == 1
        assert data["knowledge"][0]["title"] == "Use gRPC"
        assert len(data["conventions"]) == 1

    @pytest.mark.asyncio
    async def test_grpc_error(self) -> None:
        pool = _make_pool()
        pool.rag.brief_me_on = AsyncMock(
            side_effect=GRPCError(GRPCStatus.INTERNAL, "boom"),
        )
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/brief-me-on", json={
                "project_id": "p",
                "target": "x",
            })

        assert resp.status_code >= 500

    @pytest.mark.asyncio
    async def test_validation_error(self) -> None:
        pool = _make_pool()
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/brief-me-on", json={
                "project_id": "p",
                # missing target
            })

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/v1/check-conventions
# ---------------------------------------------------------------------------

class TestCheckConventions:
    @pytest.mark.asyncio
    async def test_success(self) -> None:
        pool = _make_pool()
        pool.rag.check_conventions_before_editing = AsyncMock(
            return_value=_fake_check_response(),
        )
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/check-conventions", json={
                "project_id": "test-proj",
                "paths": ["config.py"],
                "intent": "add endpoint",
            })

        assert resp.status_code == 200
        data = resp.json()
        assert len(data["results"]) == 1
        assert data["results"][0]["path"] == "config.py"
        assert len(data["results"][0]["conventions"]) == 1

    @pytest.mark.asyncio
    async def test_empty_paths_rejected(self) -> None:
        pool = _make_pool()
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/check-conventions", json={
                "project_id": "p",
                "paths": [],
            })

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/v1/find-similar
# ---------------------------------------------------------------------------

class TestFindSimilar:
    @pytest.mark.asyncio
    async def test_success(self) -> None:
        pool = _make_pool()
        pool.rag.find_similar_implementations = AsyncMock(
            return_value=_fake_find_response(),
        )
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/find-similar", json={
                "project_id": "test-proj",
                "description": "a handler class for HTTP requests",
            })

        assert resp.status_code == 200
        data = resp.json()
        assert len(data["results"]) == 1
        assert data["results"][0]["fqn"] == "proj::cls_a"
        assert data["total_searched"] == 50

    @pytest.mark.asyncio
    async def test_short_description_rejected(self) -> None:
        pool = _make_pool()
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/find-similar", json={
                "project_id": "p",
                "description": "ab",  # min_length=3
            })

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# ADR-041 phase 3.3.c: body-supplied project_id is tenant-isolated
# ---------------------------------------------------------------------------

class TestTenantIsolation:
    @pytest.mark.asyncio
    async def test_cross_company_project_hidden_as_404(self) -> None:
        # Non-admin caller in co-1 targets a project owned by co-2 → 404
        # (existence-hiding), and the rag-service RPC MUST NOT fire.
        pool = _make_pool(project_company="co-2")
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/find-similar", json={
                "project_id": "test-proj",
                "description": "a handler class for HTTP requests",
            })
        assert resp.status_code == 404
        pool.rag.find_similar_implementations.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_project_is_404(self) -> None:
        pool = _make_pool()
        pool.state.get_project = AsyncMock(
            side_effect=GRPCError(GRPCStatus.NOT_FOUND, "gone"),
        )
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post("/api/v1/brief-me-on", json={
                "project_id": "nope",
                "target": "main.py",
            })
        assert resp.status_code == 404
        pool.rag.brief_me_on.assert_not_awaited()
