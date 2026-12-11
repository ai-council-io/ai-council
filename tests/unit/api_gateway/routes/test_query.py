"""Tests for the /api/v1/query route — especially upstream error translation.

Verifies that gRPC failures from rag-service are translated into meaningful
HTTP responses rather than generic 500s.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.query import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@dataclass
class _Project:
    id: str = "p1"
    owner_id: str = "owner-x"  # never the caller → owner bypass off
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _attach_project(pool: MagicMock, *, project_company: str = "co-1") -> MagicMock:
    """Wire a get_project resolver so ``enforce_project_permission`` can run."""
    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(
        return_value=_GetProjectResp(project=_Project(company_id=project_company)),
    )
    return pool


def _make_app(
    grpc_pool: object, *, user_role: str = "admin", company_id: str = "co-1",
) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        # ADR-041 phase 3.3.c: /query gates the body-supplied project_id via
        # ``enforce_project_permission``. Default to a platform admin so the
        # happy-path tests bypass; isolation tests override role/company.
        request.state.user_id = "caller-1"
        request.state.user_role = user_role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app


def _make_pool(query_side_effect: object) -> MagicMock:
    pool = MagicMock()
    mock_rag = AsyncMock()
    mock_rag.query = AsyncMock(side_effect=query_side_effect)
    pool.rag = mock_rag
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return _attach_project(pool)


def _make_success_pool(answer: str = "42") -> MagicMock:
    pool = MagicMock()
    mock_rag = AsyncMock()

    # Build a fake QueryResponse shape the route expects
    fake_source = MagicMock()
    fake_source.fqn = MagicMock()
    fake_source.fqn.value = "pkg::mod"
    fake_source.text = "src"
    fake_source.score = 0.9
    fake_source.source_type = MagicMock()
    fake_source.source_type.name = "HYBRID"

    fake_resp = MagicMock()
    fake_resp.answer = answer
    fake_resp.sources = [fake_source]

    mock_rag.query = AsyncMock(return_value=fake_resp)
    pool.rag = mock_rag
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return _attach_project(pool)


# ---------------------------------------------------------------------------


class TestQueryRouteSuccess:
    @pytest.mark.asyncio()
    async def test_successful_query_returns_answer(self) -> None:
        pool = _make_success_pool(answer="the answer")
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/api/v1/query",
                json={"question": "what?", "project_id": "p1"},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["answer"] == "the answer"


class TestQueryRouteGrpcErrorTranslation:
    """Upstream gRPC errors must translate to meaningful HTTP statuses + bodies."""

    @pytest.mark.asyncio()
    @pytest.mark.parametrize(
        ("grpc_status", "http_status", "error_code"),
        [
            (GRPCStatus.UNAUTHENTICATED, 502, "upstream_auth_failed"),
            (GRPCStatus.RESOURCE_EXHAUSTED, 429, "rate_limited"),
            (GRPCStatus.DEADLINE_EXCEEDED, 504, "upstream_timeout"),
            (GRPCStatus.UNAVAILABLE, 503, "upstream_unavailable"),
            (GRPCStatus.INVALID_ARGUMENT, 400, "bad_request"),
            (GRPCStatus.INTERNAL, 500, "server_error"),
        ],
    )
    async def test_grpc_error_maps_to_http(
        self,
        grpc_status: GRPCStatus,
        http_status: int,
        error_code: str,
    ) -> None:
        pool = _make_pool(
            GRPCError(grpc_status, "LLM openai auth: Incorrect API key provided"),
        )
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/api/v1/query",
                json={"question": "hello there", "project_id": "p1"},
            )

        assert resp.status_code == http_status
        body = resp.json()
        # FastAPI serializes HTTPException.detail as-is
        assert body["detail"]["error"] == error_code
        assert "Incorrect API key" in body["detail"]["message"]

    @pytest.mark.asyncio()
    async def test_unexpected_exception_still_returns_500(self) -> None:
        """Non-gRPC exceptions retain the generic-500 fallback."""
        pool = _make_pool(RuntimeError("something broke"))
        app = _make_app(pool)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/api/v1/query",
                json={"question": "hello there", "project_id": "p1"},
            )

        # RuntimeError is handled specially (503) per existing behavior
        assert resp.status_code in (500, 503)


class TestQueryProjectIsolation:
    """ADR-041 phase 3.3.c: /query must gate the body-supplied project_id.

    Regression for the pre-fix hole where ANY logged-in user could ask about
    ANY project by guessing its UUID — rag-service was reached with no
    tenant/permission check.
    """

    @pytest.mark.asyncio()
    async def test_cross_company_project_hidden_as_404(self) -> None:
        # Non-admin in co-1 asks about a project owned by co-2 → 404
        # (existence-hidden), and rag-service MUST NOT be called.
        pool = _make_success_pool()
        _attach_project(pool, project_company="co-2")
        app = _make_app(pool, user_role="user", company_id="co-1")

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/api/v1/query",
                json={"question": "what?", "project_id": "p1"},
            )

        assert resp.status_code == 404
        pool.rag.query.assert_not_awaited()

    @pytest.mark.asyncio()
    async def test_in_company_no_permission_denied_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Same-company caller who lacks the ``chat:view`` grant → 403, rag NOT
        # reached. permission_cache.check is stubbed to deny (non-admin path).
        from api_gateway.authz_cache import permission_cache

        async def _deny(_pool: object, **_kwargs: object) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)
        pool = _make_success_pool()  # project in co-1 (same company)
        app = _make_app(pool, user_role="user", company_id="co-1")

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/api/v1/query",
                json={"question": "what?", "project_id": "p1"},
            )

        assert resp.status_code == 403
        pool.rag.query.assert_not_awaited()

    @pytest.mark.asyncio()
    async def test_permitted_non_admin_can_query(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A same-company caller WITH the grant reaches rag-service normally.
        from api_gateway.authz_cache import permission_cache

        async def _allow(_pool: object, **kwargs: object) -> bool:
            return kwargs.get("feature") == "chat" and kwargs.get("action") == "view"

        monkeypatch.setattr(permission_cache, "check", _allow)
        pool = _make_success_pool(answer="ok")
        app = _make_app(pool, user_role="user", company_id="co-1")

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.post(
                "/api/v1/query",
                json={"question": "what?", "project_id": "p1"},
            )

        assert resp.status_code == 200
        assert resp.json()["answer"] == "ok"
        pool.rag.query.assert_awaited_once()
