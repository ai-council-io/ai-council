"""Tests for the admin forge connection-test endpoint (T1.11.c.iii, ADR-024).

`POST /api/v1/admin/forge-providers/{provider}/test` is admin-gated and
forwards to forge-service `TestProviderConnection`.  Every credential-level
outcome is an inline 200 `{ok, error_message}`; only infra faults map to 5xx.
"""
from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from api_gateway.routes.forge_admin import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


@dataclass
class _TestResp:
    ok: bool = True
    error_message: str = ""


def _make_app(
    *,
    forge_return: _TestResp | None = None,
    forge_exc: BaseException | None = None,
    user_id: str | None = "admin-uuid",
    user_role: str | None = "admin",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    mock_forge = AsyncMock()
    mock_forge.test_provider_connection = AsyncMock(
        return_value=forge_return or _TestResp(),
        side_effect=forge_exc,
    )
    pool.forge = mock_forge
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            request.state.user_role = user_role
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestAdminGate:
    async def test_non_admin_gets_403(self) -> None:
        app, pool = _make_app(user_role="user")
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/gitlab/test")
        assert resp.status_code == 403
        pool.forge.test_provider_connection.assert_not_called()

    async def test_unauthenticated_is_denied(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/gitlab/test")
        assert resp.status_code in (401, 403)


@pytest.mark.asyncio
class TestTestConnection:
    async def test_ok_returns_200_inline_and_forwards_provider(self) -> None:
        app, pool = _make_app(forge_return=_TestResp(ok=True, error_message=""))
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/gitlab/test")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "error_message": ""}
        call = pool.forge.test_provider_connection.await_args.args[0]
        assert call.provider == "gitlab"
        # Per-user creds: forge-service resolves the caller's own OAuth app, so
        # the admin's user_id must be forwarded (empty → 400 "user_id required").
        assert call.user_id == "admin-uuid"

    async def test_failed_test_is_still_200_inline(self) -> None:
        app, _ = _make_app(
            forge_return=_TestResp(ok=False, error_message="GitLab is not configured"),
        )
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/github/test")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert body["error_message"] == "GitLab is not configured"

    async def test_unknown_provider_400_before_grpc(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/no-such-forge/test")
        assert resp.status_code == 400
        pool.forge.test_provider_connection.assert_not_called()

    async def test_unavailable_maps_to_503(self) -> None:
        app, _ = _make_app(
            forge_exc=grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE),
        )
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/gitlab/test")
        assert resp.status_code == 503

    async def test_runtime_error_maps_to_503(self) -> None:
        app, _ = _make_app(forge_exc=RuntimeError("Circuit breaker open"))
        async with await _client(app) as c:
            resp = await c.post("/api/v1/admin/forge-providers/gitlab/test")
        assert resp.status_code == 503
