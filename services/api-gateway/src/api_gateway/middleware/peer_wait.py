"""Publish the caller's ``X-AI-Council-Peer-Wait`` to the gRPC pool for the request it came with.

The pool's proxy (``grpc_clients._HealingStubProxy``) reads ``PEER_WAIT_S`` when a peer refuses a
connection: 0, the default, refuses at once — every caller that sends nothing, as before. The
contract and who may send it: ``ai_council_shared.peer_wait``.

HTTP only: a WebSocket's handler outlives any one call it makes, so it is never given a wait.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar

from ai_council_shared.peer_wait import PEER_WAIT_HEADER, parse_peer_wait
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

PEER_WAIT_S: ContextVar[float] = ContextVar("aic_peer_wait_s", default=0.0)

_HEADER = PEER_WAIT_HEADER.lower().encode("latin-1")


class PeerWaitMiddleware:
    """Set ``PEER_WAIT_S`` from the request's header for the length of the request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw = next((value for name, value in scope.get("headers", ()) if name == _HEADER), None)
        declared = raw.decode("latin-1") if raw is not None else None
        seconds = parse_peer_wait(declared)
        if declared and not seconds:
            logger.warning(
                "%s: %r is no positive number of seconds; the call will not wait", PEER_WAIT_HEADER, declared,
            )
        token = PEER_WAIT_S.set(seconds)
        try:
            await self.app(scope, receive, send)
        finally:
            PEER_WAIT_S.reset(token)
