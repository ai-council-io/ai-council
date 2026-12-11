"""A run's batch is the seed's line, the closest code first, then the oldest change (ADR-195, KC-2.21).

There is no deadline to rank by (R-KR-34 withdrawn): the queue is taken oldest change first, and a
project's daily budget decides how much of it a day takes (R-KR-53). Inside the line the seed chose,
affinity to the seed's code groups a batch, so one checkout's reviewer reads related code together.

Pinned here, without a graph: the batch a run takes from its line's candidates. The queries that feed
it are held against Neo4j in `tests/integration/test_a_review_run_takes_its_requests_once_neo4j.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.claim_review_queue import choose_batch

pytestmark = pytest.mark.requirement("R-KR-53")

BUDGET = 100_000


def _candidate(fqn: str, *, event: str, paths: tuple[str, ...] = (), chars: int = 10) -> dict[str, Any]:
    return {"fqn": fqn, "event": event, "chars": chars, "paths": list(paths)}


def test_the_closest_code_goes_first() -> None:
    seed = _candidate("seed", event="2026-10-01T09:30:00+00:00", paths=("a/x/f.py",))
    far = _candidate("far", event="2026-10-01T09:31:00+00:00", paths=("b/z/h.py",))
    close = _candidate("close", event="2026-10-01T09:50:00+00:00", paths=("a/x/g.py",))

    assert choose_batch([seed, far, close], limit=2, budget_chars=BUDGET) == ["seed", "close"]


def test_at_equal_affinity_the_oldest_change_goes_first() -> None:
    seed = _candidate("seed", event="2026-10-01T01:00:00+00:00")
    newer = _candidate("newer", event="2026-10-01T03:00:00+00:00")
    older = _candidate("older", event="2026-10-01T02:00:00+00:00")

    assert choose_batch([seed, newer, older], limit=2, budget_chars=BUDGET) == ["seed", "older"]


def test_a_recent_change_does_not_jump_the_queue() -> None:
    """No band of «fresh» changes is served ahead of older ones any more (KC-2.0 retired)."""
    seed = _candidate("seed", event="2026-10-01T01:00:00+00:00")
    old = _candidate("old", event="2026-10-01T02:00:00+00:00")
    fresh = _candidate("fresh", event="2026-10-01T09:59:00+00:00")

    assert choose_batch([seed, fresh, old], limit=2, budget_chars=BUDGET) == ["seed", "old"]


def test_a_candidate_that_does_not_fit_is_passed_over_for_a_smaller_one() -> None:
    seed = _candidate("seed", event="2026-10-01T01:00:00+00:00", chars=60)
    big = _candidate("big", event="2026-10-01T02:00:00+00:00", chars=50)
    small = _candidate("small", event="2026-10-01T03:00:00+00:00", chars=30)

    assert choose_batch([seed, big, small], limit=3, budget_chars=100) == ["seed", "small"]


@pytest.mark.requirement("R-KR-07")
def test_an_entry_the_hook_showed_whole_goes_before_closer_code_nobody_read() -> None:
    """KR-9: the queue takes what agents were shown first, and a batch is part of the queue's order —
    seeded by the read request, filled by affinity, a run of four would spend three quarters of the
    daily budget on entries nobody read while read ones wait. ``read`` is the queue's `_READ_FIRST`:
    0 for a request with a weight, 1 without."""
    seed = _candidate("seed", event="2026-10-01T01:00:00+00:00", paths=("a/x/f.py",)) | {"read": 0}
    close_unread = _candidate("close", event="2026-10-01T02:00:00+00:00", paths=("a/x/g.py",)) | {"read": 1}
    far_read = _candidate("far", event="2026-10-01T03:00:00+00:00", paths=("b/z/h.py",)) | {"read": 0}

    assert choose_batch([seed, close_unread, far_read], limit=2, budget_chars=BUDGET) == ["seed", "far"]


def test_control_among_the_read_the_closest_code_still_goes_first() -> None:
    seed = _candidate("seed", event="2026-10-01T01:00:00+00:00", paths=("a/x/f.py",)) | {"read": 0}
    far = _candidate("far", event="2026-10-01T02:00:00+00:00", paths=("b/z/h.py",)) | {"read": 0}
    close = _candidate("close", event="2026-10-01T03:00:00+00:00", paths=("a/x/g.py",)) | {"read": 0}

    assert choose_batch([seed, far, close], limit=2, budget_chars=BUDGET) == ["seed", "close"]
