"""Tests for the platform company-management REST surface (ADR-041 phase 6.1)."""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.admin_companies import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@dataclass
class _Ts:
    seconds: int = 1_700_000_000


@dataclass
class _Company:
    id: str = "co-1"
    name: str = "Acme"
    slug: str = "acme"
    status: str = "active"
    created_by: str = "admin"
    created_at: _Ts = field(default_factory=_Ts)
    updated_at: _Ts = field(default_factory=_Ts)
    disk_root: str = ""


@dataclass
class _ListResp:
    companies: list[_Company] = field(default_factory=lambda: [_Company()])
    total: int = 1


@dataclass
class _CompanyResp:
    company: _Company = field(default_factory=_Company)


def _make_app(*, user_role: str = "admin") -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    authz = AsyncMock()
    authz.list_companies = AsyncMock(return_value=_ListResp())
    authz.create_company = AsyncMock(return_value=_CompanyResp())
    authz.update_company = AsyncMock(
        return_value=_CompanyResp(company=_Company(status="suspended")),
    )
    authz.soft_delete_company = AsyncMock(
        return_value=_CompanyResp(company=_Company(status="deleted")),
    )
    pool.authz = authz
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "admin"
        request.state.user_role = user_role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestCompanyCrudAsAdmin:
    async def test_list(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/admin/companies")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["companies"][0]["name"] == "Acme"
        # Timestamp converted to ISO, not a raw epoch int.
        assert body["companies"][0]["created_at"].startswith("20")
        pool.authz.list_companies.assert_awaited()

    async def test_create(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/admin/companies", json={"name": "Acme", "slug": "acme"},
            )
        assert resp.status_code == 201
        assert resp.json()["id"] == "co-1"
        # created_by is stamped from the caller, not the body.
        sent = pool.authz.create_company.await_args.args[0]
        assert sent.created_by == "admin"

    async def test_create_with_disk_root(self) -> None:
        # ADR-041 phase 8.2: disk_root from the body is forwarded to authz and echoed.
        app, pool = _make_app()
        pool.authz.create_company.return_value = _CompanyResp(
            company=_Company(disk_root="acme/src"),
        )
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/admin/companies",
                json={"name": "Acme", "disk_root": "acme/src"},
            )
        assert resp.status_code == 201
        assert resp.json()["disk_root"] == "acme/src"
        assert pool.authz.create_company.await_args.args[0].disk_root == "acme/src"

    async def test_patch_disk_root(self) -> None:
        # disk_root present in the body reaches authz; absent stays None (unchanged).
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.patch(
                "/api/v1/admin/companies/co-1", json={"disk_root": "acme/src"},
            )
        assert resp.status_code == 200
        assert pool.authz.update_company.await_args.args[0].disk_root == "acme/src"

    async def test_patch_without_disk_root_leaves_unset(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            await c.patch(
                "/api/v1/admin/companies/co-1", json={"status": "suspended"},
            )
        # Body default is None → proto3 optional unset → unchanged on authz side.
        assert pool.authz.update_company.await_args.args[0].disk_root is None

    async def test_suspend_via_patch(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.patch(
                "/api/v1/admin/companies/co-1", json={"status": "suspended"},
            )
        assert resp.status_code == 200
        assert resp.json()["status"] == "suspended"
        sent = pool.authz.update_company.await_args.args[0]
        assert sent.id == "co-1"
        assert sent.status == "suspended"

    async def test_soft_delete(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/admin/companies/co-1")
        assert resp.status_code == 204
        pool.authz.soft_delete_company.assert_awaited_once()


@pytest.mark.asyncio
class TestGating:
    async def test_non_admin_denied_list(self) -> None:
        app, pool = _make_app(user_role="user")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/admin/companies")
        assert resp.status_code == 403
        pool.authz.list_companies.assert_not_awaited()

    async def test_non_admin_denied_create(self) -> None:
        app, pool = _make_app(user_role="user")
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/companies", json={"name": "X"})
        assert resp.status_code == 403
        pool.authz.create_company.assert_not_awaited()


@pytest.mark.asyncio
async def test_authz_unavailable_503() -> None:
    app, pool = _make_app()
    pool.authz.list_companies = AsyncMock(side_effect=RuntimeError("Circuit breaker open"))
    async with await _client(app) as c:
        resp = await c.get("/api/v1/admin/companies")
    assert resp.status_code == 503  # noqa: PLR2004


@pytest.mark.asyncio
async def test_company_cap_reached_maps_402() -> None:
    # An extension of authz-service refuses create_company with RESOURCE_EXHAUSTED at a company
    # cap → 402 Payment Required (not a generic 500).
    app, pool = _make_app()
    pool.authz.create_company = AsyncMock(
        side_effect=GRPCError(GRPCStatus.RESOURCE_EXHAUSTED, "company limit reached (3/3)"),
    )
    async with await _client(app) as c:
        resp = await c.post("/api/v1/admin/companies", json={"name": "X"})
    assert resp.status_code == 402  # noqa: PLR2004


@pytest.mark.asyncio
async def test_a_company_the_platform_refuses_maps_403() -> None:
    app, pool = _make_app()
    pool.authz.create_company = AsyncMock(
        side_effect=GRPCError(GRPCStatus.FAILED_PRECONDITION, "the platform refuses this company"),
    )
    async with await _client(app) as c:
        resp = await c.post("/api/v1/admin/companies", json={"name": "X"})
    assert resp.status_code == 403  # noqa: PLR2004
