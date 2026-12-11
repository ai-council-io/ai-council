"""Tests for the dev-server lifecycle state machine."""
from __future__ import annotations

import pytest
from ai_council_shared.dev_server_state import (
    ALL_STATUSES,
    ALLOWED_TRANSITIONS,
    CRASHED,
    NOT_REGISTERED,
    PERSISTED_STATUSES,
    RUNNING,
    START_IDEMPOTENT_RETRY_STATUSES,
    START_NO_OP_STATUSES,
    START_PROCEED_STATUSES,
    START_REJECT_STATUSES,
    STARTING,
    STOP_NO_OP_STATUSES,
    STOP_PROCEED_STATUSES,
    STOP_REJECT_STATUSES,
    STOPPED,
    is_allowed_transition,
)


def test_persisted_statuses_are_the_four_persisted_values() -> None:
    assert frozenset(
        {STARTING, RUNNING, CRASHED, STOPPED},
    ) == PERSISTED_STATUSES


def test_all_statuses_includes_synthetic_not_registered() -> None:
    assert NOT_REGISTERED in ALL_STATUSES
    assert PERSISTED_STATUSES | {NOT_REGISTERED} == ALL_STATUSES


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [
        (STARTING, RUNNING),
        (STARTING, CRASHED),
        (RUNNING, CRASHED),
        (CRASHED, STARTING),
        (STOPPED, STARTING),
    ],
)
def test_allowed_transitions(from_status: str, to_status: str) -> None:
    assert is_allowed_transition(from_status, to_status)


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [
        # No backward transitions.
        (RUNNING, STARTING),
        (CRASHED, RUNNING),
        (STOPPED, RUNNING),
        # No starting → stopped (must crash or run first).
        (STARTING, STOPPED),
        # No running → running (idempotent updates are servicer-level).
        (RUNNING, RUNNING),
        # NOT_REGISTERED is synthetic — never appears as from_status.
        (NOT_REGISTERED, STARTING),
    ],
)
def test_disallowed_transitions(from_status: str, to_status: str) -> None:
    assert not is_allowed_transition(from_status, to_status)


def test_servicer_decision_sets_for_start_partition_persisted_statuses() -> None:
    decided = (
        START_IDEMPOTENT_RETRY_STATUSES
        | START_NO_OP_STATUSES
        | START_PROCEED_STATUSES
        | START_REJECT_STATUSES
    )
    assert decided == ALL_STATUSES, (
        "every status must map to one Start decision; missing: "
        f"{ALL_STATUSES - decided}"
    )
    # No status maps to more than one bucket.
    buckets = [
        START_IDEMPOTENT_RETRY_STATUSES,
        START_NO_OP_STATUSES,
        START_PROCEED_STATUSES,
        START_REJECT_STATUSES,
    ]
    seen: set[str] = set()
    for bucket in buckets:
        overlap = bucket & seen
        assert not overlap, f"status in multiple Start buckets: {overlap}"
        seen |= bucket


def test_servicer_decision_sets_for_stop_partition_persisted_statuses() -> None:
    decided = (
        STOP_NO_OP_STATUSES | STOP_PROCEED_STATUSES | STOP_REJECT_STATUSES
    )
    assert decided == ALL_STATUSES, (
        "every status must map to one Stop decision; missing: "
        f"{ALL_STATUSES - decided}"
    )
    buckets = [
        STOP_NO_OP_STATUSES,
        STOP_PROCEED_STATUSES,
        STOP_REJECT_STATUSES,
    ]
    seen: set[str] = set()
    for bucket in buckets:
        overlap = bucket & seen
        assert not overlap, f"status in multiple Stop buckets: {overlap}"
        seen |= bucket


def test_allowed_transitions_keys_are_all_persisted_non_terminal() -> None:
    # Every persisted status that is NOT a terminal state (i.e. a Start
    # could land it back into the lifecycle) appears as a key.  Today
    # all four persisted statuses have at least one outbound edge.
    assert set(ALLOWED_TRANSITIONS) == set(PERSISTED_STATUSES)


def test_start_at_starting_is_idempotent_retry_not_reject() -> None:
    # Pinning the design decision: retry of Start while previous Start
    # is in flight returns the same workflow id (idempotent), not 409.
    # Cross-op (Stop arriving during STARTING) is the one rejected.
    assert STARTING in START_IDEMPOTENT_RETRY_STATUSES
    assert STARTING in STOP_REJECT_STATUSES


def test_stop_at_crashed_proceeds_for_cleanup() -> None:
    # A crashed row still has a (potentially) registered Caddy route +
    # agent-side registry entry.  Stop is the cleanup path.
    assert CRASHED in STOP_PROCEED_STATUSES
    assert CRASHED not in STOP_NO_OP_STATUSES
