"""Endpoint checks must run before HTTPX auth and after it rewrites a request."""
from __future__ import annotations

import httpx
import pytest
from ai_council_shared.outbound_url import OutboundUrlRefusedError
from forge_service.forge_http import Endpoint, ForgeHTTP

_BASE = "https://forge.example.test:8443/install"
_ENDPOINT = Endpoint(_BASE, "POST", ("/oauth/token",))
_URL = _BASE + "/oauth/token"


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [
    _URL.replace("https:", "http:"), _URL.replace(":8443", ""), _URL.replace("forge.", "other."),
    _URL.replace("install", "installation"), _URL + "/extra", _URL + "#fragment",
])
async def test_reject_before_auth(target: str) -> None:
    def must_not_run(request: httpx.Request) -> httpx.Request:
        pytest.fail("HTTPX started auth on the wrong endpoint")

    owner = ForgeHTTP()
    try:
        async with owner.client(_ENDPOINT) as client:
            with pytest.raises(OutboundUrlRefusedError, match="endpoint"):
                await client.post(target, auth=must_not_run)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_auth_cannot_change_the_selected_path_or_host() -> None:
    calls: list[httpx.URL] = []

    def rewrite(request: httpx.Request) -> httpx.Request:
        calls.append(request.url)
        request.url = request.url.copy_with(path="/other")
        return request

    owner = ForgeHTTP()
    try:
        async with owner.client(_ENDPOINT) as client:
            with pytest.raises(OutboundUrlRefusedError, match="endpoint"):
                await client.post(_URL, headers={"Host": "other.example.test"}, auth=rewrite)
            assert not calls
            with pytest.raises(OutboundUrlRefusedError, match="endpoint"):
                await client.post(_URL, auth=rewrite)
            assert calls == [httpx.URL(_URL)]
    finally:
        await owner.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        async with owner.client(_ENDPOINT):
            pytest.fail("closed pool was reused")
