"""MCP tool that switches the calling session's modes and context (ADR-192).

Always available regardless of the active profile (``Meta``, protected by the ModeManager). It
changes which tools ONE connection lists and may call; the registry, and every other connection,
are untouched (``mcp_server.mode_manager``, ``mcp_server.tool_view``).
"""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime

from ai_council_shared.mcp_config import SESSION_ID_HEADER

from mcp_server.incoming import incoming_connection, incoming_context, incoming_request
from mcp_server.server import mcp
from mcp_server.tool_view import announce_list_changed

logger = logging.getLogger(__name__)

_NO_SESSION = (
    "<error>This connection has no MCP session, so it has nowhere to keep a mode: the client "
    "speaks MCP 2026-07-28 over HTTP (every request stands alone) or the transport is stateless. "
    "Nothing was changed, for this client or for any other.</error>"
)
# Codex 0.169.0 ignores the notice unless its feature is on (measured on a fake model, 2026-11-27):
# the model must not read "told" as "your list is now this".
_TOLD = (
    "Your client was told its tool list changed. A client that does not act on that notice keeps "
    "the list it had until it reconnects — Codex does not, unless started with "
    "`--enable mcp_tool_list_changed` — so a tool hidden here may still be listed, and calling it is "
    "refused with the mode that hid it; a tool restored here stays unlisted there."
)


def _client_session() -> str:
    """The client's own session id (the bridge sets it), for the log and /config; "" when absent."""
    request = incoming_request()
    if request is None:
        return ""
    try:
        return (request.headers.get(SESSION_ID_HEADER) or "").strip()
    except Exception:
        return ""


def _names(tools: frozenset[str] | set[str]) -> str:
    return ", ".join(sorted(tools)) or "none"


@mcp.tool()
async def switch_mode(
    modes: list[str] | None = None,
    context: str | None = None,
) -> str:
    """Call when THIS session needs a different set of AI Council tools — read-only for a review
    (`modes=["review"]`), the full set back (`modes=[]`), or another client context. Changes only
    the session that calls it: other sessions, users and companies keep their own tool lists.
    Returns the session's new view and the tools it hid or restored; with no arguments, shows the
    current view without changing it.

    The client is told its list changed (`notifications/tools/list_changed`, on the answer to this
    call). A client that does not re-read its list on that keeps the old one until it reconnects,
    and a call to a tool this session hid is refused with the mode that hid it. Modes apply in
    order and a later one overrides an earlier: `["write", "review"]` ends read-only. A mode cannot
    add a tool the server's profile left out, does not survive a server restart, and is not a
    permission — the session can switch back. A connection without a session (MCP 2026-07-28 over
    HTTP, a stateless transport) has nowhere to keep a mode: the call is refused and changes
    nothing.

    Args:
        modes: Modes for this session, applied in order; replaces its current modes. `[]` resets
            to the context's base profile; omit to keep the modes. An unknown name is refused with
            the valid ones (analyze, onboarding, refactor, review, write).
        context: Client context for this session; sets its base profile (`ide-assistant` ->
            `review`, the others -> `dev`). Omit to keep it. An unknown name is refused with the
            valid ones.
    """
    from mcp_server.mode_manager import get_mode_manager  # noqa: PLC0415

    manager = get_mode_manager()
    if manager is None:
        return "<error>ModeManager not initialized</error>"

    ctx = incoming_context()
    connection = incoming_connection(ctx)
    registered = mcp.registered_tool_names()
    current = manager.view_of(connection)
    shown_now = manager.visible(current, registered)

    if modes is None and context is None:
        scope = "this session" if connection is not None else "this connection (no session)"
        return (
            f"View of {scope}:\n"
            f"  Context: {current.context} (profile {current.profile})\n"
            f"  Modes: {', '.join(current.modes) or 'none'}\n"
            f"  Tools visible: {len(shown_now)} of {len(registered)}\n"
            f"  Hidden here: {_names(registered - shown_now)}\n"
            "Modes are per session: other sessions keep their own lists."
        )

    if connection is None:
        return _NO_SESSION

    try:
        resolved = manager.resolve(current, modes=modes, context=context)
    except ValueError as exc:
        return f"<error>{exc}</error>"

    view = replace(
        resolved,
        switched_at=datetime.now(UTC),
        client_session=_client_session() or current.client_session,
        transport_session=connection.session_id or "",
    )
    shown_after = manager.visible(view, registered)
    manager.set_view(connection, view)

    hidden = shown_now - shown_after
    restored = shown_after - shown_now
    logger.info(
        "tool view switched: session=%s transport=%s context=%s modes=%s visible=%d/%d",
        view.client_session[:8] or "-",
        view.transport_session[:8] or "-",
        view.context,
        list(view.modes),
        len(shown_after),
        len(registered),
    )
    if not (hidden or restored):
        note = "The visible set did not change, so no list notification was sent."
    elif await announce_list_changed(ctx):
        note = _TOLD
    else:
        note = "The list notification could not be sent: reconnect the MCP client to refresh its list."

    return (
        "Changed THIS session only — other sessions, users and companies keep their own lists.\n"
        f"  Context: {view.context} (profile {view.profile})\n"
        f"  Modes: {', '.join(view.modes) or 'none (base profile)'}\n"
        f"  Tools visible: {len(shown_after)} of {len(registered)}\n"
        f"  Hidden now: {_names(hidden)}\n"
        f"  Restored: {_names(restored)}\n"
        f"  {note}"
    )
