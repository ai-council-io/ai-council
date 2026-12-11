"""``POST /api/v1/auth/refresh`` — is_active enforcement (ADR-041 phase 4.2).

A deactivated user must not be handed a fresh access token on refresh. Access
tokens are short-lived, so this (plus the login + aic_ checks) locks a
deactivated user out within one access-token TTL without making the stateless
JWT path pay a per-request state round-trip.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.auth import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@dataclass
class _UserInfo:
    id: str = "u-1"
    email: str = "user@x.io"
    name: str = "User"
    is_active: bool = True
    role: str = "user"
    settings_json: str = "{}"


@dataclass
class _GetUserResp:
    found: bool = True
    user: _UserInfo = field(default_factory=_UserInfo)


def _make_app(*, is_active: bool) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.state.get_user_by_email = AsyncMock(
        return_value=_GetUserResp(user=_UserInfo(is_active=is_active)),
    )
    app.state.grpc_pool = pool
    app.include_router(router)
    return app, pool


@pytest.fixture
def _patch_token_store(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Stub the Redis-backed rotate/revoke + company resolution."""
    import api_gateway.routes.auth as auth_mod

    monkeypatch.setattr(
        auth_mod, "rotate_refresh_token",
        AsyncMock(return_value={
            "user_id": "u-1", "email": "user@x.io", "new_token": "new-rt",
        }),
    )
    revoke = AsyncMock()
    monkeypatch.setattr(auth_mod, "revoke_refresh_token", revoke)
    monkeypatch.setattr(
        auth_mod, "_resolve_active_company", AsyncMock(return_value="co-1"),
    )
    return revoke


async def _post_refresh(app: FastAPI) -> Any:  # noqa: ANN401
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
        cookies={"refresh_token": "raw-rt"},
    ) as client:
        return await client.post("/api/v1/auth/refresh")


@pytest.mark.asyncio
async def test_deactivated_user_cannot_refresh(_patch_token_store: AsyncMock) -> None:
    app, _pool = _make_app(is_active=False)
    resp = await _post_refresh(app)
    assert resp.status_code == 401
    assert "deactivat" in resp.json()["detail"].lower()
    # The just-rotated family is killed server-side so the session is fully gone
    # (the stale browser cookie is then revoked on its next use). Mirrors the
    # existing invalid-token 401 path; FastAPI discards injected-Response cookie
    # mutations when an HTTPException is raised, so we assert the revoke, not the
    # Set-Cookie header.
    _patch_token_store.assert_awaited_once_with("new-rt")


@pytest.mark.asyncio
async def test_active_user_refreshes_ok(_patch_token_store: AsyncMock) -> None:
    app, _pool = _make_app(is_active=True)
    resp = await _post_refresh(app)
    assert resp.status_code == 200
    assert resp.json()["access_token"]
    _patch_token_store.assert_not_awaited()  # no forced revoke on the happy path


# ---------------------------------------------------------------------------
# Refresh must PRESERVE the active company
# ---------------------------------------------------------------------------


@pytest.fixture
def _spy_resolve(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Same stubs as ``_patch_token_store``, but hands back the resolve spy so a
    test can assert which preference refresh passed in."""
    import api_gateway.routes.auth as auth_mod

    monkeypatch.setattr(
        auth_mod, "rotate_refresh_token",
        AsyncMock(return_value={
            "user_id": "u-1", "email": "user@x.io", "new_token": "new-rt",
        }),
    )
    monkeypatch.setattr(auth_mod, "revoke_refresh_token", AsyncMock())
    resolve = AsyncMock(return_value="co-1")
    monkeypatch.setattr(auth_mod, "_resolve_active_company", resolve)
    return resolve


def _app_with_settings(settings_json: str) -> FastAPI:
    app = FastAPI()
    pool = MagicMock()
    pool.state.get_user_by_email = AsyncMock(
        return_value=_GetUserResp(user=_UserInfo(settings_json=settings_json)),
    )
    app.state.grpc_pool = pool
    app.include_router(router)
    return app


@pytest.mark.asyncio
async def test_refresh_carries_the_stored_company_as_preference(
    _spy_resolve: AsyncMock,
) -> None:
    """Refresh used to re-resolve with no preference, so every access-token TTL
    silently relocated the user — a company switch outlived exactly one token."""
    app = _app_with_settings('{"active_company_id": "chosen-co"}')
    resp = await _post_refresh(app)
    assert resp.status_code == 200
    assert _spy_resolve.await_args is not None
    assert _spy_resolve.await_args.kwargs["preferred"] == "chosen-co"


@pytest.mark.asyncio
async def test_refresh_without_a_stored_company_passes_no_preference(
    _spy_resolve: AsyncMock,
) -> None:
    app = _app_with_settings('{"draft_mode": true}')
    resp = await _post_refresh(app)
    assert resp.status_code == 200
    assert _spy_resolve.await_args is not None
    assert _spy_resolve.await_args.kwargs["preferred"] == ""


@pytest.mark.asyncio
async def test_refresh_survives_an_unreadable_user(_spy_resolve: AsyncMock) -> None:
    """The user fetch is already best-effort here (role/draft_mode fall back to
    defaults); the preference must degrade the same way, not break refresh."""
    app = FastAPI()
    pool = MagicMock()
    pool.state.get_user_by_email = AsyncMock(side_effect=RuntimeError("state down"))
    app.state.grpc_pool = pool
    app.include_router(router)
    resp = await _post_refresh(app)
    assert resp.status_code == 200
    assert _spy_resolve.await_args is not None
    assert _spy_resolve.await_args.kwargs["preferred"] == ""
