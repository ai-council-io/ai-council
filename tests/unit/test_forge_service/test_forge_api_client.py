"""Adapter authorization and resource checks at the HTTPX boundary, without real sockets."""

from __future__ import annotations

import httpx
import pytest
from ai_council_shared.outbound_url import OutboundUrlRefusedError
from forge_service.adapter import PushToken
from forge_service.api_client import ForgeAPIClient, next_page
from forge_service.token_auth import BearerRefreshAuth

_BASE = "https://forge.example.test/installed"
_PATH = "/api/projects/team%2Frepo"


class _Tokens:
    reads = 0
    refreshes = 0

    async def get_access_token(self) -> str:
        self.reads += 1
        return "fixture"

    async def refresh_access_token(self, _rejected_token: str | None = None, /) -> str:
        self.refreshes += 1
        return "refreshed"

    async def mint_push_token(self) -> PushToken:
        raise AssertionError("Unexpected git operation")


def _unreachable(request: httpx.Request) -> httpx.Response:
    pytest.fail(f"Unexpected {request.method} sent")


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [
    "/api-other/projects", "/oauth/token", "/api/%2e%2e/token", "/api/a%2F..%2Fb", "/api/a%5cb",
    "/api/%252e%252e/token", "/api/branches#part",
])
async def test_refused_path_is_checked_before_token_read(suffix: str) -> None:
    tokens = _Tokens()
    async with ForgeAPIClient(
        _BASE, ("/api",), BearerRefreshAuth(tokens), transport=httpx.MockTransport(_unreachable),
    ) as client:
        with pytest.raises(OutboundUrlRefusedError):
            await client.get(_BASE + suffix)
    assert tokens.reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["origin", "host", "sni"])
async def test_final_request_is_checked_before_auth_and_after_hooks(change: str) -> None:
    tokens = _Tokens()

    async def modify(request: httpx.Request) -> None:
        if change == "origin":
            request.url = httpx.URL("https://other.example.test/installed" + _PATH)
        elif change == "host":
            request.headers["Host"] = "other.example.test"
        else:
            request.extensions["sni_hostname"] = "other.example.test"

    async with ForgeAPIClient(
        _BASE, ("/api",), BearerRefreshAuth(tokens), transport=httpx.MockTransport(_unreachable),
    ) as client:
        req = client.build_request("GET", _PATH)
        await modify(req)
        with pytest.raises(OutboundUrlRefusedError):
            await client.send(req)
        assert tokens.reads == 0
        client.event_hooks["request"].append(modify)
        with pytest.raises(OutboundUrlRefusedError):
            await client.get(_PATH)
        assert tokens.reads == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "target", "redirect"])
async def test_only_a_retry_at_the_same_api_may_refresh(change: str) -> None:
    tokens = _Tokens()
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["Authorization"])
        if change == "redirect":
            return httpx.Response(302, headers={"Location": _BASE + _PATH})
        return httpx.Response(401 if len(sent) == 1 else 200)

    async def on_response(response: httpx.Response) -> None:
        if change == "target":
            response.request.url = httpx.URL(_BASE + "/oauth/token")

    async with ForgeAPIClient(
        _BASE, ("/api",), BearerRefreshAuth(tokens), transport=httpx.MockTransport(answer),
    ) as client:
        client.event_hooks["response"].append(on_response)
        if change == "none":
            assert (await client.get(_PATH)).status_code == 200
            assert sent == ["Bearer fixture", "Bearer refreshed"] and tokens.refreshes == 1
        else:
            with pytest.raises(OutboundUrlRefusedError):
                await client.get(_PATH, follow_redirects=True)
            assert sent == ["Bearer fixture"] and tokens.refreshes == 0


def test_a_continuation_preserves_encoding_and_accepts_the_default_port() -> None:
    response = httpx.Response(200, request=httpx.Request("GET", _BASE + _PATH))
    url = next_page(response, _BASE.replace("/installed", ":443/installed") + _PATH + "?page=2")
    assert str(url) == _BASE + _PATH + "?page=2"
