"""PostgreSQL failures leave this service with their cause attached.

Modelled on ``graph_service.errors`` and written for the same reason. Every RPC here ends in
SQL, and nothing caught what the driver threw: grpclib's fallback turned all of it into
``UNKNOWN: Internal Server Error`` — one status, one sentence, no cause, plus a traceback in
the log for something the CALLER did wrong.

Measured on production, 2026-09-17: a malformed UUID reaching ``GetTask`` produced
``UNKNOWN`` with a traceback, 2 344 times in one window for a single id shape. ``UNKNOWN`` is
in the shared retry set, so every one of those was retried — a request that can never succeed,
replayed, and reported to its caller as a fault of ours.

The split that matters is the same one the api-gateway convention names: **who can fix it**.
A value the caller sent that no query can accept is the caller's to fix and is
``INVALID_ARGUMENT``; a database that is down is ours and is ``UNAVAILABLE``.
"""

from __future__ import annotations

from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from sqlalchemy.exc import DBAPIError, OperationalError


def _describe(exc: BaseException) -> str:
    """The driver's own words, without the SQL.

    `str(DBAPIError)` appends the statement and its parameters — which is how a bound value
    ends up in a log line and in a caller's error message. The `orig` exception is what
    PostgreSQL actually said.
    """
    orig = getattr(exc, "orig", None)
    text = str(orig) if orig is not None else str(exc)
    return text.strip() or type(exc).__name__


def postgres_to_grpc(exc: BaseException) -> GRPCError | None:
    """Translate a database exception into the gRPC status that fits it.

    Returns ``None`` for anything that is not a database failure — including a
    :class:`GRPCError` a handler raised on purpose — so the caller re-raises it untouched.
    """
    if isinstance(exc, GRPCError):
        return None

    if isinstance(exc, OperationalError):
        # The connection, not the statement: a restart, a failover, a pool timeout. The same
        # request can succeed on a later attempt, which is what UNAVAILABLE promises.
        return GRPCError(GRPCStatus.UNAVAILABLE, _describe(exc))

    if isinstance(exc, DBAPIError):
        # asyncpg raises `DataError` for a value the column's type cannot hold — a malformed
        # UUID being the one measured on production. Deterministic and the CALLER's to fix, so
        # UNKNOWN (retryable, ours) is exactly the wrong answer: the retry cannot succeed and
        # the status blames the wrong party.
        name = type(getattr(exc, "orig", exc)).__name__
        if "DataError" in name or "InvalidTextRepresentation" in name:
            return GRPCError(GRPCStatus.INVALID_ARGUMENT, _describe(exc))
        # Everything else the driver names — integrity violations, syntax, permissions — is
        # deterministic too, but ours rather than the caller's.
        return GRPCError(GRPCStatus.INTERNAL, _describe(exc))

    return None
