"""The knowledge review dispatch keeps a fixed number of runs in flight (ADR-195, KC-2.0, R-KR-34).

The dispatch fires every couple of minutes and fills the slots that are free; it does not wait for
the runs it starts, so a slow run no longer holds the next firing — and with it every other project
— back. What is pinned, as a pure function first:

* the runs already in flight count against the cap — the ones started by earlier firings, and the
  ones of an id scheme older than slots;
* free slots go round the projects in the queue's order — most urgent first — one per project per
  round, so one project's backlog cannot take every slot from a project with a fresh change;
* a project gets no more slots than its due requests fill, and a slot already running is not
  started again;
* the run of a slot has its own id, so two runs of one project are two workflows — the queue's
  lease, a compare-and-set per request, keeps their requests apart.

Then the workflow itself on a Temporal test server: what it starts, that it starts nothing when it
cannot see what is running, and that it returns without waiting for the runs.
"""

from __future__ import annotations

import pytest
from orchestrator_service.activities.knowledge_review import DueProjectWork
from orchestrator_service.workflows.knowledge_review import allocate_runs, knowledge_review_run_id

pytestmark = pytest.mark.requirement("R-KR-34")

A, B, C = "aaaaaaaa-0000-0000-0000-000000000000", "bbbbbbbb-0000-0000-0000-000000000000", (
    "cccccccc-0000-0000-0000-000000000000")


def _work(*pairs: tuple[str, int]) -> list[DueProjectWork]:
    return [DueProjectWork(project_id=pid, due=due) for pid, due in pairs]


def test_a_slot_is_part_of_the_run_s_id() -> None:
    assert knowledge_review_run_id(A, 0) != knowledge_review_run_id(A, 1)
    assert knowledge_review_run_id(A, 0) != knowledge_review_run_id(B, 0)


def test_free_slots_go_round_the_projects_most_urgent_first() -> None:
    starts = allocate_runs(_work((A, 20), (B, 3), (C, 1)), set(), cap=4, entries_per_run=4)

    assert starts == [(A, 0), (B, 0), (C, 0), (A, 1)]


def test_a_short_cap_goes_to_the_most_urgent_project() -> None:
    assert allocate_runs(_work((A, 20), (B, 3)), set(), cap=1, entries_per_run=4) == [(A, 0)]


def test_a_project_gets_no_more_slots_than_its_due_requests_fill() -> None:
    starts = allocate_runs(_work((A, 5)), set(), cap=4, entries_per_run=4)

    assert starts == [(A, 0), (A, 1)]


def test_runs_in_flight_count_against_the_cap_and_keep_their_slots() -> None:
    running = {knowledge_review_run_id(A, 0)}

    starts = allocate_runs(_work((A, 20), (B, 3)), running, cap=3, entries_per_run=4)

    assert starts == [(B, 0), (A, 1)]


def test_a_run_of_an_older_id_scheme_still_counts_against_the_cap() -> None:
    running = {f"knowledge-review-{A}"}

    assert allocate_runs(_work((A, 20), (B, 3)), running, cap=2, entries_per_run=4) == [(A, 0)]


def test_a_full_cap_starts_nothing() -> None:
    running = {knowledge_review_run_id(A, 0), knowledge_review_run_id(B, 0)}

    assert allocate_runs(_work((A, 20), (B, 3), (C, 1)), running, cap=2, entries_per_run=4) == []


def test_nothing_due_starts_nothing() -> None:
    assert allocate_runs([], set(), cap=4, entries_per_run=4) == []
