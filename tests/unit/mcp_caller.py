"""Serve code as a tool call carrying the identity headers a session bridge would set.

`mcp_server.caller.caller_identity()` reads the incoming request and nothing else, so a test
that wants a helper to see a session has to put a REQUEST in place — the same ContextVar
`RequestCaptureMiddleware` fills in production. Headers are Starlette's own, so a lookup is
case-insensitive exactly as it is on the wire.

What this does not do: it does not exercise the transport. A test of what actually arrives
over HTTP belongs next to `test_session_id_over_the_real_transport.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from ai_council_shared.mcp_config import (
    BRANCH_HEADER,
    SESSION_ID_HEADER,
    SESSION_SOURCE_HEADER,
    TREE_HEADER,
)
from mcp_server.incoming import _REQUEST
from starlette.datastructures import Headers

__all__ = ["calling_as"]


class _Request:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = Headers(headers=headers)


@contextmanager
def calling_as(
    *, session_id: str = "", source: str = "", tree: str = "", branch: str = "",
) -> Iterator[None]:
    """Make the current task look like a served tool call from this caller."""
    headers: dict[str, str] = {}
    if session_id:
        headers[SESSION_ID_HEADER] = session_id
    if source:
        headers[SESSION_SOURCE_HEADER] = source
    if tree:
        headers[TREE_HEADER] = tree
    if branch:
        headers[BRANCH_HEADER] = branch
    token = _REQUEST.set(_Request(headers))  # type: ignore[arg-type]
    try:
        yield
    finally:
        _REQUEST.reset(token)
