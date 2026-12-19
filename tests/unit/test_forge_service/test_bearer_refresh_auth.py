"""BearerRefreshAuth flow tests (T1.3.a, ADR-024) — driven through a plain client carrying the flow."""
from __future__ import annotations

import httpx
import pytest
from forge_service.adapter import PushToken
from forge_service.token_auth import BearerRefreshAuth, TokenProvider


def _client(provider: TokenProvider, transport: httpx.AsyncBaseTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="https://forge.example.test", auth=BearerRefreshAuth(provider), transport=transport,
    )


class _FakeTokenProvider:
    """Records calls so tests can assert refresh cadence."""

    def __init__(self, access: str, refreshed: str) -> None:
        self.access = access
        self.refreshed = refreshed
        self.get_calls = 0
        self.refresh_calls = 0
        self.rejected_tokens: list[str | None] = []

    async def get_access_token(self) -> str:
        self.get_calls += 1
        return self.access

    async def refresh_access_token(self, rejected_token: str | None = None, /) -> str:
        self.refresh_calls += 1
        self.rejected_tokens.append(rejected_token)
        return self.refreshed

    async def mint_push_token(self) -> PushToken:  # pragma: no cover - unused here
        raise NotImplementedError


@pytest.mark.asyncio
async def test_auth_adds_bearer_header_on_first_request() -> None:
    provider = _FakeTokenProvider("tok-1", "tok-2")

    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization"))
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handler)
    async with _client(provider, transport) as client:
        r = await client.get("/projects")
        assert r.status_code == 200

    assert seen_auth == ["Bearer tok-1"]
    assert provider.get_calls == 1
    assert provider.refresh_calls == 0


@pytest.mark.asyncio
async def test_auth_refreshes_exactly_once_on_401() -> None:
    provider = _FakeTokenProvider("expired", "fresh")
    call_count = 0
    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        seen_auth.append(request.headers.get("Authorization"))
        if call_count == 1:
            return httpx.Response(401, json={"message": "401 Unauthorized"})
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handler)
    async with _client(provider, transport) as client:
        response = await client.get("/projects")
        assert response.status_code == 200

    assert call_count == 2
    assert seen_auth == ["Bearer expired", "Bearer fresh"]
    assert provider.refresh_calls == 1
    assert provider.rejected_tokens == ["expired"]


@pytest.mark.asyncio
async def test_auth_propagates_second_401_without_second_refresh() -> None:
    """Two consecutive 401s means the credentials are invalid — don't loop."""
    provider = _FakeTokenProvider("bad-1", "bad-2")
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(401, json={"message": "401 Unauthorized"})

    transport = httpx.MockTransport(handler)
    async with _client(provider, transport) as client:
        response = await client.get("/projects")

    assert response.status_code == 401
    assert call_count == 2
    # Refresh happens once — not twice.
    assert provider.refresh_calls == 1


@pytest.mark.asyncio
async def test_auth_does_not_refresh_on_403() -> None:
    """403 is *forbidden*, not expired — refresh would not help."""
    provider = _FakeTokenProvider("tok", "tok-2")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "403 Forbidden"})

    transport = httpx.MockTransport(handler)
    async with _client(provider, transport) as client:
        response = await client.get("/projects/99")

    assert response.status_code == 403
    assert provider.refresh_calls == 0


def test_auth_flow_does_not_buffer_response_body() -> None:
    """Polling workflows hit this client with large-body responses."""
    provider = _FakeTokenProvider("tok", "tok-2")
    auth = BearerRefreshAuth(provider)
    assert auth.requires_response_body is False
