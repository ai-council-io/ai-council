"""A review run's batch keeps the queue's classes (KR-23, ADR-195): after the seed, a code task before a
pair, and the base's backlog after both — affinity to the seed's code decides only inside a class.

WHAT TURNS THESE RED: the batch ranked by affinity across kinds (a run seeded by a code task filling its
other places with nearby pairs while a code task waits), the backlog taken before a pair, or the line's
queue no longer asking the store for the columns the batch ranks by.
"""

from __future__ import annotations

from typing import Any

from graph_service.domain.claim_review_queue import LINE_DUE_CYPHER, choose_batch

BUDGET = 100_000


def _row(
    fqn: str, *, paths: list[str], kind: int = 0, backlog: int = 0, read: int = 0, event: str = "2026-10-20",
) -> dict[str, Any]:
    """A due request as `LINE_DUE_CYPHER` returns one; ``kind`` 0 — a code task, 1 — a pair."""
    return {
        "fqn": fqn, "event": event, "first": 1, "read": read, "backlog": backlog, "kind": kind,
        "chars": 10, "paths": paths,
    }


SEED = _row("seed", paths=["services/a/x.py"])


def test_a_code_task_far_from_the_seed_goes_before_a_pair_next_to_it() -> None:
    pair = _row("pair", kind=1, paths=["services/a/y.py"], event="2026-10-01")
    code = _row("code", paths=["other/z.py"], event="2026-10-25")

    assert choose_batch([SEED, pair, code], limit=2, budget_chars=BUDGET) == ["seed", "code"]


def test_the_backlog_goes_after_a_pair_however_close_it_is() -> None:
    backlog = _row("old-base", backlog=1, paths=["services/a/y.py"])
    pair = _row("pair", kind=1, paths=["other/z.py"])

    assert choose_batch([SEED, backlog, pair], limit=2, budget_chars=BUDGET) == ["seed", "pair"]


def test_what_agents_read_still_goes_before_a_code_task_nobody_read() -> None:
    read_pair = _row("read-pair", kind=1, read=0, paths=["other/z.py"])
    unread_code = _row("unread-code", read=1, paths=["services/a/y.py"])

    assert choose_batch([SEED, unread_code, read_pair], limit=2, budget_chars=BUDGET) == ["seed", "read-pair"]


def test_control_inside_one_class_affinity_to_the_seed_still_decides() -> None:
    far = _row("far", kind=1, paths=["other/z.py"], event="2026-10-01")
    near = _row("near", kind=1, paths=["services/a/y.py"], event="2026-10-25")

    assert choose_batch([SEED, far, near], limit=2, budget_chars=BUDGET) == ["seed", "near"]


def test_the_columns_the_batch_ranks_by_are_the_columns_the_line_s_queue_asks_for() -> None:
    for column in ("first", "read", "backlog", "kind", "event", "chars", "paths"):
        assert f" AS {column}" in LINE_DUE_CYPHER, f"the batch ranks by {column}, which the store is never asked for"
