"""Neo4j failures leave this service with their cause attached.

Every RPC here ends in a Cypher statement, and until now nothing caught what
Neo4j threw. grpclib's fallback turned all of it into
``UNKNOWN: Internal Server Error`` — one status, one sentence, no cause. Two
things broke because of that:

* **Callers classify blind.** ``UNKNOWN`` is in the shared retry set, so a
  Forseti deadlock (replaying immediately is exactly right) and a transaction
  that hit ``db.memory.transaction.total.max`` (replaying the same too-large
  transaction cannot succeed) were treated identically. Observed 2026-07-27:
  the analysis worker replayed its way through a deadlock, and the
  orchestrator's external phase burned both attempts on a memory-pool refusal
  and failed the source for good.

* **The operator sees nothing.** ``job.error_message`` ends up holding
  "Internal Server Error", which names no knob, no query and no next step.

So each family is mapped to the status that describes it, and the Neo4j code
travels in the message. This is the same rule the project already applies to
degraded scans — carry the cause into the failure record, never a green lie or
an anonymous red one.
"""

from __future__ import annotations

from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from neo4j.exceptions import (
    DriverError,
    Neo4jError,
    ServiceUnavailable,
    SessionExpired,
    TransientError,
)

#: Neo4j refuses the transaction because the DBMS-wide transaction memory pool
#: is exhausted. Distinct from every other transient code: the same statement
#: will be refused again at the same size, so the caller must shrink the work
#: (or the deployment must raise the ceiling) — retrying verbatim is waste.
MEMORY_POOL_CODE = "Neo.TransientError.General.MemoryPoolOutOfMemoryError"

_MEMORY_POOL_ADVICE = (
    "the transaction exceeded dbms.memory.transaction.total.max — send smaller "
    "batches, or raise NEO4J_TX_MEMORY_MAX / NEO4J_HEAP_SIZE (and the Neo4j "
    "container memory limit with them)"
)


def _describe(exc: Neo4jError | DriverError) -> str:
    code = getattr(exc, "code", "") or type(exc).__name__
    message = getattr(exc, "message", "") or str(exc)
    return f"{code}: {message}"


def neo4j_to_grpc(exc: BaseException) -> GRPCError | None:
    """Translate a Neo4j driver exception into the gRPC status that fits it.

    Returns ``None`` for anything that is not a Neo4j failure — including a
    :class:`GRPCError` a handler raised on purpose — so the caller re-raises it
    untouched.
    """
    if isinstance(exc, TransientError):
        if getattr(exc, "code", "") == MEMORY_POOL_CODE:
            return GRPCError(
                GRPCStatus.RESOURCE_EXHAUSTED,
                f"{_describe(exc)} ({_MEMORY_POOL_ADVICE})",
            )
        # Deadlocks, lock-client-stopped, leader switches: the same statement
        # can succeed on a later attempt, which is what UNAVAILABLE promises.
        return GRPCError(GRPCStatus.UNAVAILABLE, _describe(exc))

    if isinstance(exc, ServiceUnavailable | SessionExpired):
        return GRPCError(GRPCStatus.UNAVAILABLE, _describe(exc))

    if isinstance(exc, Neo4jError | DriverError):
        # Constraint violations, syntax errors, auth failures, bad config:
        # deterministic, so retrying is pointless — but the code still has to
        # reach whoever is reading the failure.
        return GRPCError(GRPCStatus.INTERNAL, _describe(exc))

    return None
