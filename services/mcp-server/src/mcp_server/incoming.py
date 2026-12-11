"""Access the incoming MCP HTTP request (and its ``Authorization`` header).

Under streamable-http the Starlette ``Request`` for the current tool call is
published into :data:`_REQUEST` by :class:`RequestCaptureMiddleware`, which the
server installs as an SDK ``ServerMiddleware``. Both this module and the
telemetry wrapper read it from there, so the access pattern is exercised on
every tool call.

**This used to read the SDK's own ``mcp.server.lowlevel.server.request_ctx``.**
That ContextVar does not exist in mcp 2.x — the SDK dropped ambient request
state entirely (its only remaining ContextVar is for auth), and handlers are
expected to take the context explicitly. Owning the variable here is the better
end of that trade anyway: the ~40 tool functions keep their signatures, and a
private SDK internal can no longer break header propagation from underneath us.

We use it to forward the caller's ``Authorization`` header downstream to
api-gateway: every MCP tool call is then attributed to the real user / agent
that made it (their ``aic_`` key or ``vm_agent`` JWT), not a shared server
token. The gateway is the single source of truth for who the caller is.

``None`` is returned when called outside a streamable-http request (stdio,
background tasks) or before the request context is established.

The same middleware publishes the SDK request context too, so a tool can find the client
CONNECTION its call arrived on (:func:`incoming_connection`) — which is where a session's tool
view lives (``mcp_server.mode_manager``, ADR-192).
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from mcp.server.connection import Connection
    from mcp.server.context import ServerRequestContext
    from pydantic import BaseModel
    from starlette.requests import Request

    # What an SDK ServerMiddleware returns — mirrors the SDK's own annotation.
    _HandlerResult = BaseModel | dict[str, Any] | None

# The Starlette request of the tool call running on this task, or None outside
# one (stdio, background work, custom HTTP routes). Written only by
# RequestCaptureMiddleware below.
_REQUEST: ContextVar[Request | None] = ContextVar("aic_incoming_request", default=None)

# The SDK context of the request running on this task — published next to the request so that
# code reached from inside a tool (switch_mode, the telemetry stamp) can find the CONNECTION the
# call arrived on. Written only by RequestCaptureMiddleware below.
_CONTEXT: ContextVar[ServerRequestContext | None] = ContextVar("aic_incoming_context", default=None)

# Explicit override for non-MCP entrypoints (custom HTTP routes such as
# /mcp/hooks/completion-check, used by the deterministic Stop hook). The
# MCP SDK's request_ctx only exists inside tool-call handlers; a custom
# route must propagate its own caller credential through this override.
_AUTH_OVERRIDE: ContextVar[str | None] = ContextVar("aic_auth_override", default=None)


@contextmanager
def override_authorization(value: str) -> Iterator[None]:
    """Propagate an explicit ``Authorization`` value for the current task.

    Used by custom HTTP routes that act on behalf of an authenticated
    caller outside an MCP tool-call context.
    """
    token = _AUTH_OVERRIDE.set(value)
    try:
        yield
    finally:
        _AUTH_OVERRIDE.reset(token)


class RequestCaptureMiddleware:
    """Publish each tool call's Starlette request into :data:`_REQUEST`.

    An SDK ``ServerMiddleware``: mcp 2.x calls it as
    ``await mw(ctx, call_next)`` around every request, where ``ctx`` is a
    ``ServerRequestContext`` carrying ``.request``. Installed once via
    ``MCPServer(..., middleware=[RequestCaptureMiddleware()])``.

    Deliberately total and silent: it must never be the reason a tool call
    fails. A missing or odd ``ctx`` just leaves the variable unset, and every
    reader below already treats that as "no request".
    """

    async def __call__(
        self,
        ctx: ServerRequestContext,
        call_next: Callable[[ServerRequestContext], Awaitable[_HandlerResult]],
    ) -> _HandlerResult:
        # getattr, not ctx.request: the attribute is typed but the middleware
        # must not be the reason a call fails if the SDK ever omits it.
        token = _REQUEST.set(getattr(ctx, "request", None))
        context_token = _CONTEXT.set(ctx)
        try:
            return await call_next(ctx)
        finally:
            _CONTEXT.reset(context_token)
            _REQUEST.reset(token)


def incoming_request() -> Request | None:
    """Return the Starlette ``Request`` for the current tool call, or ``None``."""
    return _REQUEST.get()


def incoming_context() -> ServerRequestContext | None:
    """Return the SDK request context of the current call, or ``None`` outside one."""
    return _CONTEXT.get()


def incoming_connection(ctx: ServerRequestContext | None = None) -> Connection | None:
    """Return the client connection ``ctx`` arrived on when it outlives the request, else ``None``.

    What it cannot do, first: reach the connection through a public API. A
    ``ServerRequestContext`` carries a ``ServerSession`` built for this one request; the SDK's
    per-client ``Connection`` sits on that session's private ``_connection`` (``Context.connection``
    would expose it, but the SDK does not construct that Context yet — its TODO L54). This is the
    one place that reads it. If an SDK upgrade moves it, this returns ``None`` and every caller
    degrades SAFE: no connection gets a tool view, every list stays whole, ``switch_mode`` refuses —
    never the process-wide switch it replaced (ADR-192).
    ``tests/unit/test_mcp_server/test_one_session_mode_never_reaches_another.py`` goes red first.

    Also ``None`` for a connection that lives for ONE exchange. The 2026-07-28 single-exchange HTTP
    path and stateless HTTP build a ``Connection`` per request and give it no back-channel; the
    SDK marks exactly those with ``has_standalone_channel == False``. State kept against such a
    connection would be gone before the next call, so it is not offered as a session.
    """
    ctx = ctx if ctx is not None else _CONTEXT.get()
    session = getattr(ctx, "session", None)
    connection = getattr(session, "_connection", None)
    if connection is None or not getattr(connection, "has_standalone_channel", False):
        return None
    return connection


def incoming_authorization() -> str | None:
    """Return the raw ``Authorization`` header of the current request, or ``None``."""
    override = _AUTH_OVERRIDE.get()
    if override:
        return override
    req = incoming_request()
    if req is None:
        return None
    try:
        value = req.headers.get("authorization")  # Starlette Headers is case-insensitive
    except Exception:
        return None
    return value or None


def incoming_bearer() -> str | None:
    """Return the bearer token (without the ``Bearer `` prefix), or ``None``."""
    auth = incoming_authorization()
    if not auth:
        return None
    parts = auth.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":  # noqa: PLR2004
        return parts[1].strip() or None
    return auth.strip() or None


__all__ = [
    "RequestCaptureMiddleware",
    "incoming_authorization",
    "incoming_bearer",
    "incoming_connection",
    "incoming_context",
    "incoming_request",
    "override_authorization",
]
