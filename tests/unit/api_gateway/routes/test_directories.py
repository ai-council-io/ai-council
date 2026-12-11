"""RBAC gating for ``GET /api/v1/directories`` (ADR-041, phase 3.3.c).

Browsing the host filesystem (the precursor to create-project-from-disk) is
gated on the ``project_create:disk`` capability. Full per-company *root* scoping
lands in phase 8; here we pin that a caller without the disk-create grant is denied
(403) before any parser-service proxy call, while a platform admin passes the
gate (and only then fails on the absent parser-service → 502).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.authz_cache import permission_cache
from api_gateway.routes import directories as directories_module
from api_gateway.routes.directories import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


def _make_app(
    *,
    user_role: str = "user",
    company_id: str = "co-1",
    disk_root: str | None = "",
) -> FastAPI:
    app = FastAPI()
    pool = MagicMock()
    if disk_root is None:
        pool.authz.get_company = AsyncMock(side_effect=RuntimeError("authz down"))
    else:
        pool.authz.get_company = AsyncMock(
            return_value=SimpleNamespace(company=SimpleNamespace(disk_root=disk_root)),
        )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = user_role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


def _patch_proxy(monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]) -> None:
    """Replace the httpx client used by the route so we capture the proxied params."""

    class _FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_a: object) -> bool:
            return False

        async def get(self, _url: str, params: dict[str, str] | None = None) -> _FakeResp:
            captured["params"] = params or {}
            return _FakeResp({"directories": [], "root": (params or {}).get("subpath", "")})

    monkeypatch.setattr(directories_module.httpx, "AsyncClient", _FakeClient)


@pytest.mark.asyncio
async def test_denied_without_disk_create_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    async def _deny(_pool: object, **kwargs: Any) -> bool:
        calls.append(kwargs)
        return False

    monkeypatch.setattr(permission_cache, "check", _deny)
    app = _make_app(user_role="user")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/directories")
    assert resp.status_code == 403
    # Gate asked for exactly the disk-create capability.
    assert calls[0]["resource_type"] == "project_create"
    assert calls[0]["feature"] == "disk"
    assert calls[0]["action"] == "create"


@pytest.mark.asyncio
async def test_admin_browses_whole_volume_no_root(monkeypatch: pytest.MonkeyPatch) -> None:
    # Platform admin bypasses the gate AND skips the authz round-trip — root is
    # empty, so no ``root`` param is forwarded (full /projects browse).
    captured: dict[str, Any] = {}
    _patch_proxy(monkeypatch, captured)
    app = _make_app(user_role="admin")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/directories")
    assert resp.status_code == 200
    assert "root" not in captured["params"]
    # Admin never calls authz to resolve a disk_root.
    app.state.grpc_pool.authz.get_company.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_admin_scoped_to_company_root(monkeypatch: pytest.MonkeyPatch) -> None:
    # A granted non-admin gets their company disk_root forwarded as ``root``.
    monkeypatch.setattr(permission_cache, "check", AsyncMock(return_value=True))
    captured: dict[str, Any] = {}
    _patch_proxy(monkeypatch, captured)
    app = _make_app(user_role="user", disk_root="acme")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/directories", params={"subpath": "acme/x"})
    assert resp.status_code == 200
    assert captured["params"] == {"subpath": "acme/x", "root": "acme"}


@pytest.mark.asyncio
async def test_non_admin_null_disk_root_gets_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    # Company with NULL disk_root → no disk access (fail-closed), no proxy call.
    monkeypatch.setattr(permission_cache, "check", AsyncMock(return_value=True))
    captured: dict[str, Any] = {}
    _patch_proxy(monkeypatch, captured)
    app = _make_app(user_role="user", disk_root="")  # "" => stored NULL => no access
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/directories")
    assert resp.status_code == 200
    assert resp.json()["directories"] == []
    assert captured == {}  # never proxied


@pytest.mark.asyncio
async def test_non_admin_no_company_gets_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(permission_cache, "check", AsyncMock(return_value=True))
    captured: dict[str, Any] = {}
    _patch_proxy(monkeypatch, captured)
    app = _make_app(user_role="user", company_id="")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/directories")
    assert resp.status_code == 200
    assert resp.json()["directories"] == []
    assert captured == {}


@pytest.mark.asyncio
async def test_non_admin_authz_down_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # authz unreachable while resolving disk_root → empty, never "browse all".
    monkeypatch.setattr(permission_cache, "check", AsyncMock(return_value=True))
    captured: dict[str, Any] = {}
    _patch_proxy(monkeypatch, captured)
    app = _make_app(user_role="user", disk_root=None)  # get_company raises
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/directories")
    assert resp.status_code == 200
    assert resp.json()["directories"] == []
    assert captured == {}
