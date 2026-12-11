"""A tool call tells api-gateway it will wait out a restarting peer; a hook's request does not.

The caller of a tool call stays on the line: the stdio bridge waits up to 600 s for ``tools/call``,
and this client waits ``DEFAULT_TIMEOUT`` and never repeats a request that timed out. So the
gateway may wait for a gRPC peer that refuses connections and then send the call (defect
b1646087). A hook route has no MCP request around it: its client gives up in seconds and asks
again, and a gateway that waited for it would deliver the first request after the second.

WHAT THIS DOES NOT DO: prove the gateway reads the header — that is
``tests/unit/api_gateway/test_the_peer_wait_header_reaches_the_pool.py``.
"""

from __future__ import annotations

import httpx
import pytest
from ai_council_shared.peer_wait import MAX_PEER_WAIT_S, PEER_WAIT_HEADER, parse_peer_wait
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp_server.gateway_client import DEFAULT_TIMEOUT, _AuthenticatedClientBase
from mcp_server.incoming import RequestCaptureMiddleware, override_authorization
from mcp_server.outgoing import PEER_WAIT_S


def _gateway(seen: dict[str, str]) -> _AuthenticatedClientBase:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={})

    client = _AuthenticatedClientBase(base_url="http://api-gateway:8000")
    client._client = httpx.AsyncClient(  # noqa: SLF001 — the transport is the boundary under test
        base_url="http://api-gateway:8000", transport=httpx.MockTransport(handler),
    )
    return client


@pytest.mark.asyncio
async def test_a_tool_call_declares_the_wait() -> None:
    seen: dict[str, str] = {}
    gateway = _gateway(seen)
    server = MCPServer("peer-wait-probe", middleware=[RequestCaptureMiddleware()])

    @server.tool()
    async def brief_me_on() -> str:
        await gateway._request("POST", "/api/v1/brief-me-on", headers={"Authorization": "Bearer t"})  # noqa: SLF001
        return "ok"

    async with Client(server, mode="legacy") as client:
        result = await client.call_tool("brief_me_on", {})

    assert not result.is_error
    assert parse_peer_wait(seen.get(PEER_WAIT_HEADER.lower())) == PEER_WAIT_S


@pytest.mark.asyncio
async def test_a_hook_request_does_not() -> None:
    """The control: the same client, reached from a custom HTTP route (no MCP request)."""
    seen: dict[str, str] = {}
    with override_authorization("Bearer t"):
        await _gateway(seen)._request("GET", "/api/v1/projects")  # noqa: SLF001
    assert "authorization" in seen, "the probe saw no request at all"
    assert PEER_WAIT_HEADER.lower() not in seen


def test_the_gateway_stops_waiting_before_this_client_does() -> None:
    """Else the wait could outlast the caller, and the gateway would answer nobody."""
    assert 0 < PEER_WAIT_S < DEFAULT_TIMEOUT
    assert PEER_WAIT_S <= MAX_PEER_WAIT_S, "the gateway would cut the declared wait short"
