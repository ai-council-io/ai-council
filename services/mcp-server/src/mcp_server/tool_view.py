"""Serve each client connection the tools of its own view (ADR-192).

What this does not do, first:

* It does not decide a view: ``mcp_server.mode_manager`` resolves it and ``switch_mode`` stores it.
* It never touches the registry. A listing is the registry's answer filtered for the asking
  connection; a refused call is refused before the registry is asked. A connection that never
  switched — or that cannot be reached (``incoming_connection`` returning ``None``) — gets the
  registry's answer untouched.
* It cannot make a client re-read its list. The server declares ``tools.listChanged``, and
  ``switch_mode`` sends ``notifications/tools/list_changed`` on its own answer; a client that
  ignores both keeps its old list. A call to a tool that list still shows is then refused HERE,
  naming the mode that hid it and sending ``list_changed`` again, instead of the SDK's
  ``Unknown tool``.

Two seams, both the SDK's own:

    CouncilMCPServer        list_tools() and call_tool(), overridden. A refusal is raised as the
                            SDK's ToolError, so it reaches the client as the SDK's own tool-error
                            result, enveloped for whichever protocol era the connection speaks.
                            call_tool is also the one door every call passes, so it hands a
                            failed tool's cause back to the agent: since mcp 2.1 the SDK shows a
                            non-ToolError failure as the bare tool name. It hands back only what
                            the exception says; a tool whose text is not fit for the model must
                            raise ToolError with one that is.
    ListChangedCapability   a ServerMiddleware that sets capabilities.tools.listChanged in the
                            initialize answer. The SDK derives the flag from NotificationOptions
                            that MCPServer offers no way to pass (its TODO L53); this server does
                            change a session's list, so it says so.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from mcp import types
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

from mcp_server.incoming import incoming_connection, incoming_context
from mcp_server.mode_manager import get_mode_manager

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from mcp.server.context import ServerRequestContext
    from pydantic import BaseModel

    _HandlerResult = BaseModel | dict[str, Any] | None

logger = logging.getLogger(__name__)


async def announce_list_changed(ctx: ServerRequestContext | None) -> bool:
    """Tell the client that sent ``ctx`` its tool list changed, on the stream of THAT request.

    Request-scoped on purpose: the notification then travels in the SSE answer to the POST that
    caused it, which every client reads — including ``council-hooks mcp-bridge``, which never opens the
    standalone GET stream a connection-scoped notification would take. Returns whether it was
    sent; a failure is logged and never fails the call it rides on.
    """
    if ctx is None:
        return False
    try:
        await ctx.session.send_notification(
            types.ToolListChangedNotification(), related_request_id=ctx.request_id,
        )
    except Exception:
        logger.warning("could not send notifications/tools/list_changed", exc_info=True)
        return False
    return True


class CouncilMCPServer(MCPServer[Any]):
    """The MCPServer whose listing and calls follow the asking connection's tool view."""

    def registered_tool_names(self) -> frozenset[str]:
        """What the server registered — every connection's ceiling. Read, never written."""
        return frozenset(self._tool_manager._tools)  # noqa: SLF001

    async def list_tools(self) -> list[types.Tool]:
        tools = await super().list_tools()
        manager = get_mode_manager()
        connection = incoming_connection()
        if manager is None or connection is None:
            return tools
        view = manager.view_of(connection)
        if manager.is_default(view):
            return tools
        visible = manager.visible(view, self.registered_tool_names())
        return [tool for tool in tools if tool.name in visible]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any = None,  # noqa: ANN401 — the SDK's own Context, passed through untouched
    ) -> Any:  # noqa: ANN401 — the SDK's CallToolResult | InputRequiredResult, passed through
        manager = get_mode_manager()
        if manager is not None:
            ctx = incoming_context()
            connection = incoming_connection(ctx)
            view = manager.view_of(connection)
            refusal = manager.refusal(view, name, self.registered_tool_names())
            if refusal is not None:
                logger.info(
                    "refused %s for session %s: %s",
                    name,
                    view.session_label() or "-",
                    "hidden by its own view" if refusal.hidden_by_view else "not in the server profile",
                )
                if refusal.hidden_by_view:
                    # The client offered a tool its list should no longer hold: tell it again.
                    await announce_list_changed(ctx)
                raise ToolError(refusal.text)
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            # Since mcp 2.1 (python-sdk #3314) a tool that raises anything but ToolError reaches
            # the client as "Error executing tool <name>" only; the text stays in the server log.
            # Our tools write their failures FOR the agent — a gateway refusal and its reason, a
            # missing token and the command that fixes it — so the cause is handed back, worded as
            # mcp 2.0.0 worded it. This is the one door every call passes, whatever wrappers the
            # tool carries. The SDK logs a ToolError without a traceback, so it is logged here.
            cause = exc.__cause__
            if cause is None:
                raise
            logger.warning("tool %s failed: %s", name, cause, exc_info=cause)
            raise ToolError(f"{exc}: {cause}") from cause


class ListChangedCapability:
    """Declare ``capabilities.tools.listChanged`` in the ``initialize`` answer.

    An SDK ``ServerMiddleware``. Only ``initialize`` is touched, and only when the answer has a
    ``tools`` capability to qualify; every other request passes through as it came.
    """

    async def __call__(
        self,
        ctx: ServerRequestContext,
        call_next: Callable[[ServerRequestContext], Awaitable[_HandlerResult]],
    ) -> _HandlerResult:
        result = await call_next(ctx)
        if getattr(ctx, "method", None) != "initialize" or not isinstance(result, dict):
            return result
        capabilities = result.get("capabilities")
        tools = capabilities.get("tools") if isinstance(capabilities, dict) else None
        if isinstance(tools, dict):
            tools["listChanged"] = True
        return result


__all__ = ["CouncilMCPServer", "ListChangedCapability", "announce_list_changed"]
