"""Public-path exemption for the shared-conversation view (migration 025).

``GET /api/v1/shared/{token}`` must bypass ``AuthMiddleware`` so anonymous
visitors can open a share link; ``POST /api/v1/shared/{token}/import`` must
NOT — minting an editable fork requires a registered user.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from api_gateway.middleware.auth import _PUBLIC_SHARED_VIEW_RE, AuthMiddleware
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


def test_regex_matches_only_the_get_view() -> None:
    assert _PUBLIC_SHARED_VIEW_RE.fullmatch("/api/v1/shared/abc123")
    assert _PUBLIC_SHARED_VIEW_RE.fullmatch("/api/v1/shared/tok_with-dashes")
    # The import sub-path must NOT match (it stays authenticated).
    assert not _PUBLIC_SHARED_VIEW_RE.fullmatch("/api/v1/shared/abc123/import")
    # A different resource must not match.
    assert not _PUBLIC_SHARED_VIEW_RE.fullmatch("/api/v1/conversations/abc")


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/api/v1/shared/{token}")
    async def shared(token: str) -> dict:
        return {"token": token}

    @app.post("/api/v1/shared/{token}/import")
    async def import_shared(request: Request, token: str) -> dict:
        return {"user_id": getattr(request.state, "user_id", None)}

    app.state.grpc_pool = MagicMock()
    return app


async def _request(method: str, path: str) -> int:
    transport = ASGITransport(app=_app())
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.request(method, path)  # no Authorization header
    return resp.status_code


@pytest.mark.asyncio
async def test_get_shared_view_is_public() -> None:
    # No Authorization header — middleware must let it through to the handler.
    assert await _request("GET", "/api/v1/shared/sometoken") == 200


@pytest.mark.asyncio
async def test_import_requires_auth() -> None:
    # The import POST is not exempt — middleware 401s before the handler.
    assert await _request("POST", "/api/v1/shared/sometoken/import") == 401
