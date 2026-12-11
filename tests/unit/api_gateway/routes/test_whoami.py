"""Tests for ``GET /api/v1/auth/whoami`` — caller identity from request.state.

The endpoint is the single source of truth the MCP server uses to attribute
telemetry per-user. It must echo whatever ``AuthMiddleware`` stamped on
``request.state``, uniformly for ``aic_`` keys and ``vm_agent`` JWTs, with no DB
round-trip.
"""
from __future__ import annotations

from api_gateway.routes.auth import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


def _make_app(
    *,
    user_id: str,
    user_email: str,
    company_id: str,
    jwt_type: str,
) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        request.state.user_email = user_email
        request.state.company_id = company_id
        request.state.jwt_type = jwt_type
        return await call_next(request)

    app.include_router(router)
    return app


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_whoami_echoes_api_key_identity() -> None:
    app = _make_app(
        user_id="u-1", user_email="a@b.c", company_id="co-1", jwt_type="session",
    )
    async with await _client(app) as c:
        resp = await c.get("/api/v1/auth/whoami")
    assert resp.status_code == 200
    assert resp.json() == {
        "user_id": "u-1",
        "user_email": "a@b.c",
        "company_id": "co-1",
        "jwt_type": "session",
    }


async def test_whoami_echoes_vm_agent_identity() -> None:
    # A vm_agent JWT resolves to the VM owner + the VM's company (auth.py).
    app = _make_app(
        user_id="owner-1", user_email="owner@x.y", company_id="co-9", jwt_type="vm_agent",
    )
    async with await _client(app) as c:
        resp = await c.get("/api/v1/auth/whoami")
    body = resp.json()
    assert body["user_id"] == "owner-1"
    assert body["company_id"] == "co-9"
    assert body["jwt_type"] == "vm_agent"
