"""``GET /api/v1/auth/me/permissions`` — effective permissions for the UI (phase 5.1)."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.auth import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


def _make_app(*, user_role: str = "user", company_id: str = "co-1") -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = MagicMock()

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u-1"
        request.state.user_role = user_role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app


async def _get(app: FastAPI) -> Any:  # noqa: ANN401
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        return await client.get("/api/v1/auth/me/permissions")


@pytest.mark.asyncio
async def test_platform_admin_short_circuits(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = AsyncMock()
    monkeypatch.setattr(permission_cache, "get_effective", spy)
    resp = await _get(_make_app(user_role="admin"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["is_platform_admin"] is True
    assert body["is_company_manager"] is False
    assert body["permissions"] == []
    spy.assert_not_awaited()  # admin needs no authz round-trip


@pytest.mark.asyncio
async def test_member_grants_surfaced(monkeypatch: pytest.MonkeyPatch) -> None:
    eff = EffectivePermissions(
        is_company_manager=False,
        grants=(
            Grant("project_feature", "*", "code", "view", 1),
            Grant("settings", "", "vms", "edit", 0),
        ),
    )
    monkeypatch.setattr(permission_cache, "get_effective", AsyncMock(return_value=eff))
    resp = await _get(_make_app())
    assert resp.status_code == 200
    body = resp.json()
    assert body["is_platform_admin"] is False
    perms = body["permissions"]
    assert {"resource_type": "project_feature", "scope_id": "*", "feature": "code",
            "action": "view", "allow": True} in perms
    assert {"resource_type": "settings", "scope_id": "", "feature": "vms",
            "action": "edit", "allow": False} in perms


@pytest.mark.asyncio
async def test_company_manager_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    eff = EffectivePermissions(is_company_manager=True, grants=())
    monkeypatch.setattr(permission_cache, "get_effective", AsyncMock(return_value=eff))
    body = (await _get(_make_app())).json()
    assert body["is_company_manager"] is True


@pytest.mark.asyncio
async def test_fail_closed_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    # authz unreachable + cache cold → None → empty grants, no 5xx.
    monkeypatch.setattr(permission_cache, "get_effective", AsyncMock(return_value=None))
    resp = await _get(_make_app())
    assert resp.status_code == 200
    body = resp.json()
    assert body["permissions"] == []
    assert body["is_platform_admin"] is False
    assert body["is_company_manager"] is False


@pytest.mark.asyncio
async def test_a_frozen_member_is_shown_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-120. A removed member or a suspended company is refused by every check on the server,
    the manager and owner bypasses included (`permission_cache.check`). The UI's mirror must say
    the same, or it draws pages whose every call is refused — and it cannot tell an owner from a
    frozen owner without this flag, because ownership is the one bypass it applies itself."""
    eff = EffectivePermissions(
        is_company_manager=True,
        grants=(Grant("project_feature", "*", "code", "view", 1),),
        access_enabled=False,
    )
    monkeypatch.setattr(permission_cache, "get_effective", AsyncMock(return_value=eff))
    body = (await _get(_make_app())).json()
    assert body["access_enabled"] is False
    assert body["is_company_manager"] is False
    assert body["permissions"] == []


@pytest.mark.asyncio
async def test_an_active_member_is_marked_active(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control for the test above: the flag is carried, not hard-wired."""
    eff = EffectivePermissions(is_company_manager=False, grants=())
    monkeypatch.setattr(permission_cache, "get_effective", AsyncMock(return_value=eff))
    body = (await _get(_make_app())).json()
    assert body["access_enabled"] is True
    admin = (await _get(_make_app(user_role="admin"))).json()
    assert admin["access_enabled"] is True
