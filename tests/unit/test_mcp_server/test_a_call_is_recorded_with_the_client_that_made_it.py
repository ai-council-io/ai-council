"""A tool call's telemetry names the MCP client that made it, as the client named itself.

Until 2026-11-17 every row of `mcp_tool_call` carried the server's own constants —
`ai-council-mcp` and `0.1.0` on all 14 669 calls of thirty days — so Council could not tell a
Claude Code from a Codex, nor one version from another
(`knowledge/note/a209b92adb1b4e538b90c66135de8fa9`). The client names itself in `clientInfo`:
in the `initialize` handshake (Codex 0.169.0 sent `codex-mcp-client`, `0.169.0`, measured
through a recording proxy 2026-11-17), or in the request envelope on protocol 2026-07-28. The
SDK keeps both as the session's `client_params`, and that is what is read.

Driven by the SDK's own client against a server carrying the project's real request-capture
middleware, over both protocols. What it cannot see: the stdio bridge in front of a Claude Code
session — what name lands there is measured live.
"""
from __future__ import annotations

import json

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import Implementation
from mcp_server.incoming import RequestCaptureMiddleware
from mcp_server.telemetry.context import TelemetryContextProvider

CODEX = Implementation(name="codex-mcp-client", title="Codex", version="0.169.0")


def _server() -> MCPServer:
    server = MCPServer("client-info-probe", middleware=[RequestCaptureMiddleware()])
    provider = TelemetryContextProvider()

    @server.tool()
    def whoami() -> str:
        ctx = provider.get_context(session_id="s")
        return json.dumps([ctx.client_name, ctx.client_version])

    return server


async def _recorded(mode: str, client_info: Implementation | None) -> list[str]:
    async with Client(_server(), mode=mode, client_info=client_info) as client:  # type: ignore[arg-type]
        result = await client.call_tool("whoami", {})
    return json.loads(result.content[0].text)  # type: ignore[union-attr]


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_the_client_s_own_name_and_version_are_recorded(mode: str) -> None:
    assert await _recorded(mode, CODEX) == ["codex-mcp-client", "0.169.0"]


async def test_two_clients_are_told_apart() -> None:
    other = Implementation(name="claude-code", version="2.1.326")
    assert await _recorded("legacy", other) == ["claude-code", "2.1.326"]
    assert await _recorded("legacy", CODEX) == ["codex-mcp-client", "0.169.0"]


def test_outside_a_request_no_client_is_invented() -> None:
    ctx = TelemetryContextProvider().get_context(session_id="s")
    assert (ctx.client_name, ctx.client_version) == ("", "")
