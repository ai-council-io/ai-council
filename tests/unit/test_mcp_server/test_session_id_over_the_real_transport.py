"""Which session a tool call belongs to, decided over the REAL transport.

Every other test in this area hands ``extract_session_id`` a fake object with a
``headers`` dict, and every one of them passed on 2026-08-18 while production
attributed nothing at all: 100% of calls named on 2026-08-17, zero the day the
mcp 2.0 image reached the server. A stub cannot notice that the transport
stopped carrying sessions, because the stub IS the part that changed.

So this drives the actual SDK app — `MCPServer.streamable_http_app()` with our
`RequestCaptureMiddleware` installed — over ASGI, and asserts what the telemetry
resolver sees. Protocol revision 2026-07-28 routes on the
``mcp-protocol-version`` header: anything outside the handshake versions is a
self-contained POST with no ``initialize`` and no ``Mcp-Session-Id``, which is
exactly the shape that broke us.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from ai_council_shared.mcp_config import SESSION_ID_HEADER
from mcp.server.mcpserver import MCPServer
from mcp_server.incoming import RequestCaptureMiddleware, incoming_request
from mcp_server.telemetry.context import TelemetryContextProvider
from mcp_types import (
    CLIENT_CAPABILITIES_META_KEY,
    PROTOCOL_VERSION_META_KEY,
)

#: A revision the handshake list does not contain, so the manager routes to the
#: modern self-contained path. Read off the SDK rather than hardcoded prose.
_MODERN_PROTOCOL = "2026-07-28"
_LEGACY_PROTOCOL = "2025-06-18"


def _app() -> Any:
    """The real server app with one tool that reports the resolved session."""
    server = MCPServer("test-council", middleware=[RequestCaptureMiddleware()])
    provider = TelemetryContextProvider()

    @server.tool()
    def whose_session() -> str:
        """Return the session id the telemetry layer would record."""
        return provider.extract_session_id(incoming_request())

    return server.streamable_http_app()


@asynccontextmanager
async def _client() -> AsyncIterator[httpx.AsyncClient]:
    """A client over the real app, with its lifespan actually running.

    The streamable-HTTP session manager creates its task group in the app's
    lifespan; skipping it (the default with a bare ASGI transport) fails every
    request with "Task group is not initialized", which would look like a
    transport bug rather than a missing setup step.
    """
    app = _app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        # Loopback WITH a port: the SDK ships a DNS-rebinding guard whose default
        # allowlist is ``127.0.0.1:*`` / ``localhost:*``, so a bare host (or a
        # made-up name like "testserver") is refused with 421.
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8080",
        ) as client:
            yield client


async def _post(
    client: httpx.AsyncClient, body: dict, headers: dict[str, str],
) -> httpx.Response:
    return await client.post(
        "/mcp",
        json=body,
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            # The modern route classifies on headers BEFORE parsing the body and
            # then cross-checks the two, so the method belongs in both places.
            "mcp-method": str(body.get("method", "")),
            "mcp-name": str((body.get("params") or {}).get("name", "")),
            **headers,
        },
    )


def _tool_text(resp: httpx.Response) -> str:
    """The tool's returned text, from either a JSON body or an SSE frame."""
    raw = resp.text
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        raw = next(
            line[len("data:"):].strip()
            for line in raw.splitlines()
            if line.startswith("data:")
        )
    payload = json.loads(raw)
    return str(payload["result"]["content"][0]["text"])


async def _call(headers: dict[str, str]) -> str:
    """POST one self-contained tools/call and return the tool's answer."""
    # The 2026-07-28 envelope: what `initialize` used to establish once now
    # travels in `_meta` on every request, which is precisely why the revision
    # needs no session and stopped carrying one.
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "whose_session",
            "arguments": {},
            "_meta": {
                PROTOCOL_VERSION_META_KEY: _MODERN_PROTOCOL,
                CLIENT_CAPABILITIES_META_KEY: {},
            },
        },
    }
    async with _client() as client:
        resp = await _post(client, body, headers)
    assert resp.status_code == 200, resp.text
    return _tool_text(resp)


@pytest.mark.asyncio
class TestOverTheModernProtocol:
    """The revision Claude Code speaks — and the one that removed sessions."""

    async def test_the_spawner_s_header_names_the_session(self) -> None:
        answer = await _call({
            "mcp-protocol-version": _MODERN_PROTOCOL,
            SESSION_ID_HEADER: "ws-7",
        })
        assert answer == "ws-7"

    async def test_without_it_the_call_is_unattributed(self) -> None:
        """The live 2026-08-18 shape, now asserted instead of discovered.

        No handshake, no transport session, nobody named the run — so the honest
        answer is nothing. It used to be a per-process hash shared by every
        client on the machine.
        """
        answer = await _call({"mcp-protocol-version": _MODERN_PROTOCOL})
        assert answer == ""


@pytest.mark.asyncio
async def test_a_legacy_client_still_gets_its_transport_session() -> None:
    """A handshake-era client is not broken by any of this.

    Its POST carries a session the transport minted, and reading it stays the
    fallback — a `uuid4().hex`, so the assertion is on shape, not on a value the
    SDK chose.
    """
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": _LEGACY_PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "legacy-probe", "version": "0"},
        },
    }
    async with _client() as client:
        resp = await _post(client, body, {})
    assert resp.status_code == 200, resp.text
    minted = resp.headers.get("mcp-session-id")
    assert minted and len(minted) == 32, (
        "the handshake path still mints a transport session — that is the only "
        "reason the legacy branch in extract_session_id is kept"
    )
