"""Edge guard: reject malformed UUID path params with 404, not 500.

Most resource ids in the URL space are UUIDs that flow straight into UUID-typed
SQL columns downstream. A non-UUID value (e.g. a client bug putting the literal
``undefined`` in the path) used to reach ``asyncpg`` and raise a ``DataError``,
which grpclib relays to the gateway as an opaque ``UNKNOWN`` → surfaced as a
**500 with a noisy traceback** for what is really just a malformed request.

This guard validates the UUID-shaped path params at the gateway boundary — the
one place every request passes through — and rejects with **404** for HTTP
routes and close code **4404** for WebSocket routes (uniform with the
not-found / not-owned existence-hiding the routes already use; a malformed id
can never name a real row, so it leaks nothing). Registered as a GLOBAL
dependency in ``create_app`` so it runs for every route, BEFORE the per-route
RBAC dependencies that would otherwise call downstream with the bad id.

Global dependencies apply to WebSocket routes too, so the injected parameter
MUST be ``HTTPConnection`` (the shared base of ``Request`` and ``WebSocket``)
— annotating ``Request`` here breaks every WS handshake with a ``TypeError``
at dependency resolution, because no ``Request`` exists in websocket scope.

Scope: only path-param NAMES known to be UUIDs everywhere they appear are
checked. Non-UUID path params (``token``, ``provider``, ``key``, ``filename``,
``role``, ``host`` …) are deliberately excluded. Malformed UUIDs arriving via
query string or request body are out of scope here — those are far rarer and
not part of the URL surface this guard covers.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

# Path-param names that are ALWAYS resource UUIDs across the gateway routes.
# Conservative on purpose: a name listed here must NEVER carry a non-UUID value
# (otherwise a legitimate request would 404), so only verified-UUID names are
# included. A UUID param NOT listed simply keeps the old behaviour — no
# regression, just not yet hardened.
_UUID_PATH_PARAMS: frozenset[str] = frozenset({
    "id",
    "project_id",
    "task_id",
    "conversation_id",
    "artifact_id",
    "company_id",
    "machine_id",
    "role_id",
    "vm_id",
    "user_id",
    "job_id",
    "key_id",
    "archive_id",
})


def _is_uuid(value: object) -> bool:
    """True iff ``value`` is a string Postgres/asyncpg would accept as a UUID."""
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return True


# App-level close code for "resource not found", matching task_ws.py.
_WS_CLOSE_NOT_FOUND = 4404


def enforce_uuid_path_params(conn: HTTPConnection) -> None:
    """Global dependency: reject a request whose UUID path param is malformed.

    Runs before route handlers and RBAC dependencies, so a garbage id never
    reaches a downstream UUID-typed query (where it would 500). HTTP routes
    get a 404; WebSocket routes are closed with 4404 before the handler runs.
    """
    for name, value in conn.path_params.items():
        if name in _UUID_PATH_PARAMS and not _is_uuid(value):
            if conn.scope["type"] == "websocket":
                raise WebSocketException(
                    code=_WS_CLOSE_NOT_FOUND, reason="Not found"
                )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not found",
            )


__all__ = ["enforce_uuid_path_params"]
