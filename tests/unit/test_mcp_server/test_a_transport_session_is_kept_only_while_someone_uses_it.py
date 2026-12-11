"""A transport session is kept only while a client uses it.

2026-10-01, production, read-only (knowledge/note/850d06fe88f24da2b9ec57444fdbbbf8): about 15 000
``GET /mcp`` a day arrived without an ``Mcp-Session-Id``. mcp 2.0.0 registered a NEW session for every
request that named none and only then refused it (``400 Bad Request: Missing session ID``), kept a
session its client had DELETEd, and closed nothing for idleness — ``MCPServer`` did not even forward
the manager's ``session_idle_timeout``. The container's RSS went 160 -> 593 MiB in 36 hours, flat at
night when the GETs stopped.

mcp 2.2.0 fixed all three in the SDK (release notes: "A client DELETE frees its session immediately,
and a refused opening request no longer leaves a session behind"; idle sessions expire after 30
minutes; at most 10 000 sessions). mcp-server takes the fix by requiring ``mcp>=2.2.0``. These tests
pin the PROPERTY against the app ``main()`` serves — ``CouncilMCPServer.streamable_http_app`` with the
path ``mcp.run`` passes and the SDK's own defaults — so a later bump that loses it, or a server that
switches it off, turns red instead of leaking again.

Driven over the real SDK app with its lifespan running. Each refusal is compared with what the SDK
answers, and each "nothing is kept" has a control that keeps one: a counter that cannot move would
otherwise read as a pass.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp_server.tool_view import CouncilMCPServer

#: The path ``main()`` serves on (``mcp_server.server._HTTP_PATH``).
_PATH = "/mcp"
_SSE = {"Accept": "text/event-stream"}
_JSON = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
_INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
#: A revision outside the handshake list: the SDK serves it on its modern, session-less path.
_MODERN_PROTOCOL = "2026-07-28"


@asynccontextmanager
async def _serving(
    **app_options: Any,  # noqa: ANN401 — passed to the SDK's streamable_http_app untouched
) -> AsyncIterator[tuple[httpx.AsyncClient, StreamableHTTPSessionManager]]:
    """The production app class over ASGI, with the lifespan that owns the session task group."""
    server = CouncilMCPServer("transport-session-test")
    app = server.streamable_http_app(streamable_http_path=_PATH, **app_options)
    # Loopback WITH a port: the SDK's DNS-rebinding guard allows ``127.0.0.1:*`` only.
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8080",
    ) as client:
        yield client, server.session_manager


def _sessions(manager: StreamableHTTPSessionManager) -> int:
    # The SDK keeps no public count; this map is what the leak grew.
    return len(manager._server_instances)  # noqa: SLF001


async def _initialize(client: httpx.AsyncClient) -> str:
    response = await client.post(_PATH, headers=_JSON, content=json.dumps(_INITIALIZE))
    assert response.status_code == 200, response.text
    session = response.headers.get("mcp-session-id")
    assert session, "initialize answered without a session id"
    return session


async def _call(client: httpx.AsyncClient, session: str, request_id: int) -> httpx.Response:
    return await client.post(
        _PATH, headers={**_JSON, "mcp-session-id": session},
        content=json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "tools/list"}),
    )


class TestARequestThatCannotOpenASessionLeavesNone:
    @pytest.mark.parametrize(
        ("method", "headers", "status"),
        [
            ("GET", _SSE, 400),     # the production shape: 14 665 of them in one day
            ("GET", {}, 400),
            ("DELETE", {}, 400),
            ("PUT", {}, 405),
            ("POST", _JSON, 400),   # a POST that is not an initialize
        ],
        ids=["get-sse", "get-plain", "delete", "put", "post-not-initialize"],
    )
    async def test_it_is_refused_and_no_session_is_left_behind(
        self, method: str, headers: dict[str, str], status: int,
    ) -> None:
        body = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/list"}) if method == "POST" else None
        async with _serving() as (client, manager):
            response = await client.request(method, _PATH, headers=headers, content=body)

            assert response.status_code == status, response.text
            assert _sessions(manager) == 0, "a refused request left a session behind"

            # Control: the counter moves when a session IS opened.
            await _initialize(client)
            assert _sessions(manager) == 1


class TestWhatTheClientEndsOrAbandonsIsFreed:
    async def test_a_session_the_client_deletes_is_freed_at_once(self) -> None:
        async with _serving() as (client, manager):
            session = await _initialize(client)
            assert _sessions(manager) == 1

            response = await client.delete(_PATH, headers={"mcp-session-id": session})

            assert response.status_code == 200
            assert _sessions(manager) == 0, "a DELETEd session was kept"

    async def test_the_server_closes_idle_sessions_by_default(self) -> None:
        # What main() runs: no idle option passed, so the SDK's default must close idle sessions.
        async with _serving() as (_client, manager):
            assert manager.session_idle_timeout is not None
            assert manager.session_idle_timeout > 0

    async def test_an_unused_session_is_closed_and_its_client_is_told_so(self) -> None:
        async with _serving(session_idle_timeout=0.3) as (client, manager):
            session = await _initialize(client)
            assert _sessions(manager) == 1

            await asyncio.sleep(1.0)

            assert _sessions(manager) == 0, "an idle session was kept"
            # What the client sees next: the SDK's 404, on which the stdio bridge re-initialises.
            response = await _call(client, session, 2)
            assert response.status_code == 404

    async def test_a_session_in_use_is_kept_past_the_idle_timeout(self) -> None:
        async with _serving(session_idle_timeout=0.4) as (client, manager):
            session = await _initialize(client)
            for request_id in range(2, 8):  # ~0.9 s of steady use, more than twice the timeout
                await asyncio.sleep(0.15)
                response = await _call(client, session, request_id)
                assert response.status_code == 200, response.text
            assert _sessions(manager) == 1


class TestWhatTheSdkMustStillAnswer:
    async def test_a_get_naming_an_unknown_session_gets_404(self) -> None:
        async with _serving() as (client, manager):
            response = await client.get(_PATH, headers={**_SSE, "mcp-session-id": "never-issued"})
            assert response.status_code == 404
            assert _sessions(manager) == 0

    async def test_a_request_on_the_modern_path_opens_no_session(self) -> None:
        async with _serving() as (client, manager):
            response = await client.get(
                _PATH, headers={**_SSE, "mcp-protocol-version": _MODERN_PROTOCOL},
            )
            assert response.status_code == 405
            assert _sessions(manager) == 0


def test_the_running_server_is_the_class_these_tests_drive() -> None:
    """``main()`` serves ``mcp_server.server.mcp`` through ``mcp.run`` -> ``streamable_http_app``."""
    from mcp_server.server import mcp

    assert isinstance(mcp, CouncilMCPServer)
