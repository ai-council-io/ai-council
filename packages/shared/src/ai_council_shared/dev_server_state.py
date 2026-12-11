"""Dev-server lifecycle state machine (T10.4.followup-e).

Shared by orchestrator (servicer pre-flight checks + activity invariants)
and state-service (conditional UPDATEs).  Single source of truth for
which transitions are allowed and which states gate concurrent lifecycle
operations.

Persistent statuses live on ``state_service.models.DevServer.status``
(CHECK constraint mirrors the four persisted values).  ``not_registered``
is a synthetic value used in API responses when no row exists for a
task — it is never written to the table.

Transition diagram::

    not_registered ──Start──> starting ──bind-verify ok──> running
                                  │                          │
                                  │ bind-verify fail         │ Stop
                                  ▼                          ▼
                               crashed ◄──sweep NOT_FOUND── (delete row)
                                  │
                                  │ Start retry (in-place)
                                  ▼
                              starting ...

``stopped`` is reserved for a future "graceful stop, keep history"
feature; today Stop hard-deletes the row.  Treated as a no-op state
for both Start (transition allowed) and Stop (already stopped).
"""
from __future__ import annotations

# Persisted statuses — must match the dev_server.status CHECK constraint.
STARTING = "starting"
RUNNING = "running"
CRASHED = "crashed"
STOPPED = "stopped"

# Synthetic status: row absent from dev_server table.  Returned by
# state-service GetDevServer when no row exists; never persisted.
NOT_REGISTERED = "not_registered"

PERSISTED_STATUSES: frozenset[str] = frozenset(
    {STARTING, RUNNING, CRASHED, STOPPED},
)
ALL_STATUSES: frozenset[str] = PERSISTED_STATUSES | {NOT_REGISTERED}


# Persisted-to-persisted transitions only — INSERT (NOT_REGISTERED →
# STARTING) and DELETE (any → NOT_REGISTERED) are not status changes
# and are governed by ``register_dev_server`` / ``unregister_dev_server``
# directly.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    STARTING: frozenset({RUNNING, CRASHED}),
    RUNNING: frozenset({CRASHED}),
    CRASHED: frozenset({STARTING}),
    STOPPED: frozenset({STARTING}),
}


# Statuses where Start should reject concurrent attempts at the servicer
# pre-flight check (active lifecycle, must finish before next op).  Stop
# during STARTING returns 409; Stop during RUNNING / CRASHED proceeds.
START_BLOCKING_STATUSES: frozenset[str] = frozenset({STARTING})

# Statuses where Stop should reject concurrent attempts (Stop activity
# in flight).  Currently empty because Stop is short (<5s) and does not
# leave the row in an intermediate state — STOPPING is reserved for a
# future feature.  Pre-flight Stop@STARTING → 409 handled separately.
STOP_BLOCKING_STATUSES: frozenset[str] = frozenset()


# Servicer pre-flight decisions for Start.
START_IDEMPOTENT_RETRY_STATUSES: frozenset[str] = frozenset({STARTING})
START_NO_OP_STATUSES: frozenset[str] = frozenset({RUNNING})
START_PROCEED_STATUSES: frozenset[str] = frozenset(
    {NOT_REGISTERED, STOPPED, CRASHED},
)
START_REJECT_STATUSES: frozenset[str] = frozenset()  # empty for now

# Servicer pre-flight decisions for Stop.
STOP_NO_OP_STATUSES: frozenset[str] = frozenset({NOT_REGISTERED, STOPPED})
STOP_PROCEED_STATUSES: frozenset[str] = frozenset({RUNNING, CRASHED})
STOP_REJECT_STATUSES: frozenset[str] = frozenset({STARTING})


def is_allowed_transition(from_status: str, to_status: str) -> bool:
    """Return True iff a persisted status can transition to another.

    Pure function; safe to call without DB access.  Used by both the
    state-service repository (to gate conditional UPDATEs) and the
    orchestrator activities (to assert pre-conditions before writing).
    """
    return to_status in ALLOWED_TRANSITIONS.get(from_status, frozenset())


__all__ = [
    "ALL_STATUSES",
    "ALLOWED_TRANSITIONS",
    "CRASHED",
    "NOT_REGISTERED",
    "PERSISTED_STATUSES",
    "RUNNING",
    "STARTING",
    "START_BLOCKING_STATUSES",
    "START_IDEMPOTENT_RETRY_STATUSES",
    "START_NO_OP_STATUSES",
    "START_PROCEED_STATUSES",
    "START_REJECT_STATUSES",
    "STOPPED",
    "STOP_BLOCKING_STATUSES",
    "STOP_NO_OP_STATUSES",
    "STOP_PROCEED_STATUSES",
    "STOP_REJECT_STATUSES",
    "is_allowed_transition",
]
