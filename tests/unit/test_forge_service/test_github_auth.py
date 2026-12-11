"""GitHubAppAuth flow tests (T1.4.a, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.adapter import PushToken
from forge_service.github.auth import GitHubAppAuth, InstallationToken
from forge_service.github.client import build_github_client


def _installation_token(value: str = "iat", *, seconds: int = 3600) -> InstallationToken:
    return InstallationToken(
        token=value,
        expires_at=datetime.now(UTC) + timedelta(seconds=seconds),
    )


class _FakeInstallationTokenProvider:
    def __init__(self, first: str, refreshed: str) -> None:
        self._first = _installation_token(first)
        self._refreshed = _installation_token(refreshed)
        self.get_calls = 0
        self.refresh_calls = 0

    async def get_installation_token(self) -> InstallationToken:
        self.get_calls += 1
        return self._first

    async def refresh_installation_token(self) -> InstallationToken:
        self.refresh_calls += 1
        return self._refreshed

    async def mint_push_token(  # pragma: no cover - unused here
        self, repo: str | None = None,
    ) -> PushToken:
        raise NotImplementedError


@pytest.mark.asyncio
async def test_auth_stamps_bearer_accept_and_api_version_headers() -> None:
    provider = _FakeInstallationTokenProvider("iat-1", "iat-2")
    observed_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed_headers.append(dict(request.headers))
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handler)
    async with build_github_client(
        "https://api.github.com", provider, transport=transport,
    ) as client:
        await client.get("/repos/acme/alpha/branches")

    headers = observed_headers[0]
    assert headers["authorization"] == "Bearer iat-1"
    assert headers["accept"] == "application/vnd.github+json"
    assert headers["x-github-api-version"] == "2022-11-28"
    assert provider.refresh_calls == 0


@pytest.mark.asyncio
async def test_auth_refreshes_exactly_once_on_401() -> None:
    provider = _FakeInstallationTokenProvider("stale", "fresh")
    call_count = 0
    auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        auth_headers.append(request.headers.get("authorization"))
        if call_count == 1:
            return httpx.Response(401, json={"message": "Bad credentials"})
        return httpx.Response(200, json=[])

    transport = httpx.MockTransport(handler)
    async with build_github_client(
        "https://api.github.com", provider, transport=transport,
    ) as client:
        response = await client.get("/installation/repositories")

    assert response.status_code == 200
    assert call_count == 2
    assert auth_headers == ["Bearer stale", "Bearer fresh"]
    assert provider.refresh_calls == 1


@pytest.mark.asyncio
async def test_auth_propagates_second_401_without_second_refresh() -> None:
    provider = _FakeInstallationTokenProvider("bad-1", "bad-2")
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"message": "Bad credentials"})

    transport = httpx.MockTransport(handler)
    async with build_github_client(
        "https://api.github.com", provider, transport=transport,
    ) as client:
        response = await client.get("/installation/repositories")

    assert response.status_code == 401
    assert calls == 2
    assert provider.refresh_calls == 1


@pytest.mark.asyncio
async def test_auth_does_not_refresh_on_403() -> None:
    """403 = App lacks permission; re-minting the same token won't help."""
    provider = _FakeInstallationTokenProvider("ok", "still-ok")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Forbidden"})

    transport = httpx.MockTransport(handler)
    async with build_github_client(
        "https://api.github.com", provider, transport=transport,
    ) as client:
        response = await client.get("/repos/acme/alpha")

    assert response.status_code == 403
    assert provider.refresh_calls == 0


def test_auth_flow_does_not_buffer_response_body() -> None:
    """Polling workflows hit this client with large bodies."""
    provider = _FakeInstallationTokenProvider("x", "y")
    assert GitHubAppAuth(provider).requires_response_body is False


def test_installation_token_is_frozen_slots() -> None:
    params = InstallationToken.__dataclass_params__  # type: ignore[attr-defined]
    assert params.frozen is True
    assert params.slots is True
