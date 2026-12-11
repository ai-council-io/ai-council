"""The bridge answers Prometheus on its own port with how its chat turns ended (RN-1.0).

The bridge is not in compose; the stack's Prometheus reaches it as `host.docker.internal:9100`,
the port it already serves the chat on. The scrape carries no credential (Prometheus has none
for the bridge), and nothing it returns names one: the series hold outcomes, an address without
userinfo and a reason, never a token.
"""

from __future__ import annotations

import ast
import inspect
import logging
from http import HTTPStatus
from typing import Any

import claude_bridge.main  # importing the bridge makes its turn meter
import httpx
import pytest
from claude_bridge.chat_settings_http import METRICS_PATH, ChatSettingsHttp, server_logger
from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request


def _door() -> ChatSettingsHttp:
    return ChatSettingsHttp(
        api_gateway_url="http://gateway.test", jwt_secret="test-secret-at-least-32-bytes-long-xxxxx",
    )


async def test_a_scrape_without_a_token_gets_the_turn_counts() -> None:
    response = await _door()(object(), Request(path=METRICS_PATH, headers=Headers()))

    assert response is not None
    assert response.status_code == HTTPStatus.OK
    assert response.headers["Content-Type"].startswith("text/plain")
    body = response.body.decode()
    assert 'claude_cli_calls_total{outcome="answered",process="claude-bridge"}' in body


async def test_the_chat_handshake_still_passes_through() -> None:
    upgrade = Headers({"Upgrade": "websocket", "Connection": "Upgrade"})

    assert await _door()(object(), Request(path=METRICS_PATH, headers=upgrade)) is None


async def test_a_path_beside_it_is_still_not_found() -> None:
    response: Any = await _door()(object(), Request(path="/metrics/extra", headers=Headers()))

    assert response.status_code == HTTPStatus.NOT_FOUND


async def _accept(connection: ServerConnection) -> None:
    await connection.close()


async def _scrape(path: str) -> int:
    """GET *path* from a real websockets server built as the bridge builds it."""
    async with serve(
        _accept, "127.0.0.1", 0, process_request=_door(), logger=server_logger(),
    ) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as client:
            return (await client.get(f"http://127.0.0.1:{port}{path}")).status_code


def _rejections(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("connection rejected")]


async def test_an_answered_scrape_is_not_logged_as_a_rejected_connection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """websockets calls every non-upgrade answer "connection rejected", the 200 included.

    Prometheus reads this port every 15 s, so the bridge's log said "connection rejected
    (200 OK)" four times a minute — read by its owner as a failure (2026-10-30).
    """
    caplog.set_level(logging.INFO, logger="websockets.server")

    assert await _scrape(METRICS_PATH) == HTTPStatus.OK

    assert _rejections(caplog) == []


async def test_a_refused_request_still_says_so(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="websockets.server")

    assert await _scrape("/metrics/extra") == HTTPStatus.NOT_FOUND

    assert _rejections(caplog) == ["connection rejected (404 Not Found)"]


def test_the_bridge_serves_with_that_logger() -> None:
    """The quiet answer holds only if the real server is built with it — read the call."""
    tree = ast.parse(inspect.getsource(claude_bridge.main.BridgeServer.serve).lstrip())
    serves = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "serve"
    ]
    loggers = [
        ast.unparse(keyword.value) for call in serves for keyword in call.keywords
        if keyword.arg == "logger"
    ]

    assert loggers == ["server_logger()"]
