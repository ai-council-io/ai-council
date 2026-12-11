"""gRPC → HTTP error translation for api-gateway routes.

Centralizes how upstream gRPC failures are surfaced to REST clients:

* Preserves the upstream gRPC status distinction (e.g. ``UNAUTHENTICATED`` vs
  ``UNAVAILABLE``) by mapping each to a semantically appropriate HTTP status.
* Returns a structured body ``{"error": <stable code>, "message": <text>}`` so
  the UI / MCP server can display an actionable message instead of a generic
  "Internal server error".
* Keeps route handlers focused on business logic — a single
  ``except GRPCError`` / ``raise grpc_error_to_http(exc) from exc`` replaces the
  ad-hoc ``except Exception`` → 500 pattern.

Status code rationale — what the reader does with each, not only what it means:

* ``INTERNAL`` / ``UNKNOWN`` / ``DATA_LOSS`` and every status the table does not name → 500.
  The call ran and failed; asking again repeats the failure. NOT 502: the UI's HTTP client
  repeats 502 and 503 by itself (``ui/src/lib/api-client.ts``), so a failed write answered 502
  was sent twice more — and a write that failed halfway can land twice. 500 is also what
  HTTP means here (502 is "an INVALID response from upstream"; a gRPC status is a valid one)
  and what the canonical gRPC mapping gives. ``UNKNOWN`` is the common case, not a rare one:
  grpclib answers ``UNKNOWN`` for any exception a servicer does not catch. (2026-09-22; until
  then this table answered 502, a leftover of the LLM chat it was written for, whose upstream
  was an external provider.)
* ``ABORTED`` → 409: the thing changed between the caller's read and this write — a stale
  compare-and-set, or an entry found by the probe and gone by the write (graph-service's
  knowledge and convention writes, 2026-10-14). The remedy is the caller's: read again, redo.
  agent-gateway also sends ``ABORTED`` — "the agent's session ended before it answered" — and
  that meaning is the named override :data:`AGENT_AWAY_IS_503` on the routes that dispatch to an
  agent.
* ``UNAVAILABLE`` → 503: the call did not run; asking again later is the remedy.
* ``DEADLINE_EXCEEDED`` → 504: the call MAY have run — never repeat a write on it.
* ``UNIMPLEMENTED`` → 501: the server does not have the method (a version skew), not a fault
  a retry fixes.
* ``UNAUTHENTICATED`` from an upstream → 502, *not* 401. It means a credential Council holds
  for another system (a tracker key, a provider key) was refused; the caller's own session is
  fine, and 401 would sign them out.
* ``RESOURCE_EXHAUSTED`` → 429 so retry middlewares and clients back off.
* ``ALREADY_EXISTS`` / ``FAILED_PRECONDITION`` → 409 conflict: the caller can fix both, and a
  5xx invites a retry that cannot succeed.

One table for the whole gateway (ADR-122). A route decides a status itself only where
the status MEANS something route-specific — and says so with a named ``overrides``
mapping below, not with a table of its own: the ten private tables this replaced each
decided every status they never looked at, and sent ``PERMISSION_DENIED``,
``NOT_FOUND`` and ``ALREADY_EXISTS`` to 500 or 503. A ``GRPCError`` no route turned into
a response reaches :func:`grpc_error_response`, registered app-wide in ``main.py``.
Held by ``tests/unit/api_gateway/test_no_route_decides_a_grpc_status_it_did_not_read.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple, overload

from fastapi import HTTPException
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.websockets import WebSocket

logger = logging.getLogger(__name__)


class _HttpMapping(NamedTuple):
    http_status: int
    error_code: str


_GRPC_TO_HTTP: dict[GRPCStatus, _HttpMapping] = {
    GRPCStatus.UNAUTHENTICATED: _HttpMapping(502, "upstream_auth_failed"),
    GRPCStatus.RESOURCE_EXHAUSTED: _HttpMapping(429, "rate_limited"),
    GRPCStatus.INVALID_ARGUMENT: _HttpMapping(400, "bad_request"),
    GRPCStatus.DEADLINE_EXCEEDED: _HttpMapping(504, "upstream_timeout"),
    GRPCStatus.UNAVAILABLE: _HttpMapping(503, "upstream_unavailable"),
    GRPCStatus.NOT_FOUND: _HttpMapping(404, "not_found"),
    GRPCStatus.PERMISSION_DENIED: _HttpMapping(403, "permission_denied"),
    # Both mean the CALLER can act — a name already taken, a state that
    # forbids the operation right now. They used to reach the 502 default,
    # which reads as "the server is broken, retry": the caller waits for a
    # recovery that cannot come, because nothing will change until they
    # change the request. 409 for each, and the server's own sentence says
    # which one it is.
    GRPCStatus.ALREADY_EXISTS: _HttpMapping(409, "already_exists"),
    GRPCStatus.FAILED_PRECONDITION: _HttpMapping(409, "failed_precondition"),
    # Changed since the caller read it (the canonical gRPC meaning of ABORTED): re-read, redo.
    GRPCStatus.ABORTED: _HttpMapping(409, "aborted"),
    GRPCStatus.INTERNAL: _HttpMapping(500, "server_error"),
    GRPCStatus.UNKNOWN: _HttpMapping(500, "server_error"),
    GRPCStatus.DATA_LOSS: _HttpMapping(500, "server_error"),
    GRPCStatus.UNIMPLEMENTED: _HttpMapping(501, "not_implemented"),
}

_DEFAULT_MAPPING = _HttpMapping(500, "server_error")

# The statuses whose meaning depends on the route, named once so a route opts in by name.
#
# Settings and credential routes (system config, forge and ticket credentials, OAuth
# starts): FAILED_PRECONDITION there means the INSTALLATION must be
# configured first — encryption keys missing, a provider not set up, an address the
# outbound guard refuses. The settings pages read 412 as exactly that and print the
# server's sentence (`readable-error.ts`, `AnalysisSourcesPage`, `TicketSourcesSettingsPage`).
PRECONDITION_IS_412: Mapping[GRPCStatus, int] = MappingProxyType(
    {GRPCStatus.FAILED_PRECONDITION: 412},
)
# Company and role administration: FAILED_PRECONDITION is the platform refusing the change
# (a system role, the default company, a company an extension refuses) — 403, not a conflict
# the caller can resolve by retrying differently; RESOURCE_EXHAUSTED is a capacity limit an
# extension sets (seats, companies) — 402, which the admin screens name as a plan matter.
LICENCE_AND_POLICY_STATUSES: Mapping[GRPCStatus, int] = MappingProxyType(
    {GRPCStatus.FAILED_PRECONDITION: 403, GRPCStatus.RESOURCE_EXHAUSTED: 402},
)
# Routes that dispatch straight to a VM agent through agent-gateway (the attachment upload):
# agent-gateway answers FAILED_PRECONDITION when no agent is connected for the VM, and ABORTED
# when the agent's session ended before it answered — a second dial for the same VM evicted it,
# or the gateway tore it down. Both mean the AGENT is away, and the person's remedy is the same:
# try again once it is back — 503. ABORTED does not prove the operation did not run on the VM,
# which is why nothing repeats a write on it by itself (ADR-124: the UI repeats 503 for reads
# only). The override is still needed after the table learned ABORTED (409 since ADR-148's second
# amendment, 2026-10-14): 409 tells the caller to re-read and redo, and there is nothing to
# re-read while the agent is gone — the remedy is to wait for it, which is what 503 says.
AGENT_AWAY_IS_503: Mapping[GRPCStatus, int] = MappingProxyType(
    {GRPCStatus.FAILED_PRECONDITION: 503, GRPCStatus.ABORTED: 503},
)


def _http_status(status: GRPCStatus, overrides: Mapping[GRPCStatus, int] | None) -> int:
    if overrides and status in overrides:
        return overrides[status]
    return _GRPC_TO_HTTP.get(status, _DEFAULT_MAPPING).http_status


def grpc_error_to_http(exc: GRPCError) -> HTTPException:
    """Translate a :class:`grpclib.GRPCError` into a FastAPI :class:`HTTPException`.

    The returned exception carries a structured detail payload — the stable code from the
    table above and the server's own sentence:

    .. code-block:: json

        {"error": "server_error", "message": "<what the servicer said when it failed>"}
    """
    mapping = _GRPC_TO_HTTP.get(exc.status, _DEFAULT_MAPPING)
    message = exc.message or ""
    return HTTPException(
        status_code=mapping.http_status,
        detail={"error": mapping.error_code, "message": message},
    )


def grpc_error_to_http_text(
    exc: GRPCError,
    *,
    fallback: str = "",
    overrides: Mapping[GRPCStatus, int] | None = None,
) -> HTTPException:
    """Same status table as :func:`grpc_error_to_http`, but ``detail`` is a plain string.

    Two renderings, one table — deliberately.

    ``routes/conversations.py`` used to carry a SECOND, hand-written status table. Two
    tables answering one question is how the read and write paths of ``conventions.py``
    drifted apart, and the second copy is always the one that stops being right: that
    one silently mapped ``ALREADY_EXISTS`` and ``PERMISSION_DENIED`` — both caller-fixable
    — to ``500``.

    What could NOT simply be deleted is the detail SHAPE. ``grpc_error_to_http`` returns
    ``detail={"error": ..., "message": ...}``; the conversations table returned a bare
    string, and that string is an API contract: ``ui/src/features/chat/components/
    ShareDialog.tsx`` renders ``resp.data.detail`` verbatim in a toast, so handing it an
    object would print ``[object Object]`` to the user. The status mapping is universal;
    the body shape belongs to the route. Hence one table and two renderings rather than
    one of each.

    ``fallback`` is used when the server sent no message, so a route keeps whatever
    sentence it had already written for that case.

    ``overrides`` names what a status means on THIS route — :data:`PRECONDITION_IS_412`,
    :data:`LICENCE_AND_POLICY_STATUSES`, or a route's own documented mapping. It changes
    only the statuses it names; every other one keeps the table.
    """
    return HTTPException(
        status_code=_http_status(exc.status, overrides),
        detail=exc.message or fallback or _unexplained(exc),
    )


def _unexplained(exc: GRPCError) -> str:
    """What a person reads when neither the server nor the route said anything.

    The status by name — never ``str(exc)``, which renders the exception tuple
    (``(<Status.PERMISSION_DENIED: 7>, None, None)``) into a toast.
    """
    name = exc.status.name if exc.status is not None else "UNKNOWN"
    return f"The service refused the request ({name}) without saying why"


@overload
async def grpc_error_response(conn: Request, exc: Exception) -> Response: ...
@overload
async def grpc_error_response(conn: WebSocket, exc: Exception) -> None: ...
async def grpc_error_response(conn: HTTPConnection, exc: Exception) -> Response | None:
    """App-level answer for a ``GRPCError`` no route turned into a response.

    Registered in ``main.py``. A route that re-raises, or never catches, used to hand
    FastAPI an unhandled exception: a text/plain ``500 Internal Server Error`` without the
    server's sentence, whatever the status. Now it gets the table and the sentence.

    Logged here because nothing upstream did: a server-side status (5xx) at WARNING with
    the traceback, a caller-side one at INFO — a refused request is not an incident.

    A WebSocket has no response to send: it is closed with 1011 (server error) instead.
    The two overloads say exactly that — Starlette types its handler as either the HTTP
    shape (returns a response) or the WebSocket shape (returns nothing), and this one
    function serves both scopes.
    """
    if not isinstance(exc, GRPCError):  # registered for GRPCError; typed for Starlette
        raise exc
    answer = grpc_error_to_http_text(exc)
    method = conn.scope.get("method", "WS")
    status_name = exc.status.name if exc.status is not None else "UNKNOWN"
    if answer.status_code >= 500:
        logger.warning(
            "gRPC %s reached %s %s unhandled; answered %d: %s",
            status_name, method, conn.url.path, answer.status_code, exc.message,
            exc_info=exc,
        )
    else:
        logger.info(
            "gRPC %s reached %s %s unhandled; answered %d: %s",
            status_name, method, conn.url.path, answer.status_code, exc.message,
        )
    if isinstance(conn, WebSocket):
        # A close reason is capped at 123 BYTES by the protocol.
        reason = str(answer.detail).encode()[:120].decode(errors="ignore")
        await conn.close(code=1011, reason=reason)
        return None
    return JSONResponse(status_code=answer.status_code, content={"detail": answer.detail})
