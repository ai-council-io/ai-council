"""A tool that fails still tells the agent why.

mcp 2.1.0 changed what a client sees when a tool raises anything but ``ToolError``: only
``Error executing tool <name>``, with the exception's text kept on the server (python-sdk #3314,
``UnexpectedToolError``). The tools here report their failures in the exception's text, written for
the agent — a gateway refusal and its reason (ADR-140, ``enforcement``), a missing token and the
command that fixes it (``gateway_client``) — and most of them raise ``RuntimeError``. Taking mcp 2.2.0
for its session fixes would have replaced every one of those with the bare tool name.

``CouncilMCPServer.call_tool`` is the one door every call passes, whatever wrappers a tool carries,
and it hands the cause back: the agent reads what mcp 2.0.0 showed it,
``Error executing tool <name>: <cause>``. Driven through the real SDK client on both protocol eras.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError
from mcp_server.tool_view import CouncilMCPServer

_CAUSE = "the gateway refused: project 'p' belongs to another company (needs knowledge:view)"
_ERAS = ["legacy", "2026-07-28"]


def _server(tool: Callable[[], str]) -> CouncilMCPServer:
    server = CouncilMCPServer("failing-tool-test")
    server.tool(name="probe")(tool)
    return server


async def _call(server: CouncilMCPServer, era: str) -> Any:  # noqa: ANN401 — the SDK's CallToolResult
    async with Client(server, mode=era) as client:
        return await client.call_tool("probe", {})


def _text(result: Any) -> str:  # noqa: ANN401 — the SDK's CallToolResult
    return result.content[0].text if result.content else ""


@pytest.mark.parametrize("era", _ERAS)
async def test_a_tool_that_raises_tells_the_agent_its_cause(era: str) -> None:
    def probe() -> str:
        """Fail the way a gateway-backed tool fails."""
        raise RuntimeError(_CAUSE)

    result = await _call(_server(probe), era)

    assert result.is_error
    assert _text(result) == f"Error executing tool probe: {_CAUSE}", (
        "the agent was not told why the tool failed"
    )


@pytest.mark.parametrize("era", _ERAS)
async def test_a_tool_error_reaches_the_agent_as_the_sdk_words_it(era: str) -> None:
    # Control: the SDK's own anticipated-failure path, untouched by the conversion.
    def probe() -> str:
        """Refuse deliberately."""
        raise ToolError(_CAUSE)

    result = await _call(_server(probe), era)

    assert result.is_error
    assert _text(result) == f"Error executing tool probe: {_CAUSE}"


@pytest.mark.parametrize("era", _ERAS)
async def test_a_tool_that_succeeds_is_untouched(era: str) -> None:
    def probe() -> str:
        """Succeed."""
        return "fine"

    result = await _call(_server(probe), era)

    assert not result.is_error
    assert _text(result) == "fine"
