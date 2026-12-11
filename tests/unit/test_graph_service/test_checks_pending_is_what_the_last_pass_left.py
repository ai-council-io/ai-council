"""KR-37: how many positions still name code never compared is the sweep's number — its completion step
counts the project's positions and writes the count on the project's review state, with the pass's time —
and the health reads it as of that pass. Nothing counts positions across the installation any more: that
count read every branch and every position of the stand once a minute for /metrics (≈154 million store
accesses a day, defect `knowledge/note/72fab74ea6af461aa958d5fcf203a4f5`).

A project no pass has completed says "not measured" — `None`, never 0. A state an older writer left has
the pass's time and no number: that is not a measurement either.

WHAT TURNS THIS RED: the completion writing what it measured, or only what the listing handed it, instead
of what the count found; a pass with nothing left not writing its 0; the health counting positions again
(the statement tagged `claim-review-queue:checks-pending`); a state without a number read as 0; the pass's
time not beside the number; the gauge exported as 0 for an installation no pass measured.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from graph_service.domain import claim_review_queue
from graph_service.domain.claim_measuring import (
    PASS_CYPHER,
    STILL_PENDING_CYPHER,
    CheckFinding,
    complete_pending_checks,
)
from graph_service.domain.claim_review_queue import CHECKS_PASS_CYPHER, ProjectReviewHealth, knowledge_review_health
from graph_service.domain.claim_reviews import review_state_fqn
from graph_service.review_health_metrics import KnowledgeReviewHealthCollector, reading_of
from prometheus_client import CollectorRegistry, generate_latest

from tests.neo4j_work import statement_name

pytestmark = pytest.mark.requirement("R-KR-13")

P, Q = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
PASSED = "2026-11-09T09:00:31+00:00"
CHECKS_PENDING = "ai_council_knowledge_review_checks_pending"


class _Store:
    """The repository as the completion and the health read meet it: the count of positions still holding
    unknown code and the projects' review states answer by statement tag; every statement is recorded,
    the writes of a transaction too."""

    def __init__(self, *, still_pending: int = 0, states: list[dict[str, Any]] | None = None) -> None:
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self._still_pending = still_pending
        self._states = list(states or [])

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
        name = statement_name(cypher)
        self.ran.append((name, dict(params)))
        if name == statement_name(STILL_PENDING_CYPHER):
            return [{"pending": self._still_pending}]
        if name == statement_name(CHECKS_PASS_CYPHER):
            return list(self._states)
        return []

    @asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_Store]:
        del labels
        yield self

    def written(self) -> dict[str, Any]:
        [params] = [params for name, params in self.ran if name == statement_name(PASS_CYPHER)]
        return params


class TestThePassWritesWhatItLeft:
    async def test_a_pass_with_nothing_listed_writes_zero_with_its_time(self) -> None:
        store = _Store(still_pending=0)

        await complete_pending_checks(store, project_id=P, findings=[], now=datetime(2026, 11, 9, 9, tzinfo=UTC))  # type: ignore[arg-type]

        written = store.written()
        assert (written["fqn"], written["pending"], written["count"], written["why"]) == (review_state_fqn(P), 0, 0, "")
        assert written["now"] == "2026-11-09T09:00:00+00:00", "the number goes with the pass that counted it"

    async def test_the_number_is_what_the_count_found_not_what_the_listing_handed_over(self) -> None:
        """Seven positions still hold unknown code — one a review holds leased, which the listing leaves
        out, and the rest past what git could answer — and the pass handed over one unreadable finding:
        the state says seven, the count's answer, not one."""
        store = _Store(still_pending=7)
        finding = CheckFinding("c1", "a1", "b1", unreadable="a1 is not in the clone")

        report = await complete_pending_checks(store, project_id=P, findings=[finding])  # type: ignore[arg-type]

        assert (report.unreadable, report.still_pending, report.measured) == (1, 0, 0)
        written = store.written()
        assert (written["pending"], written["count"], written["why"]) == (7, 1, "a1 is not in the clone")
        [counted] = [params for name, params in store.ran if name == statement_name(STILL_PENDING_CYPHER)]
        assert counted["pid"] == P, "the count is the project's own"

    async def test_the_count_runs_after_the_completion_and_the_write_last(self) -> None:
        store = _Store(still_pending=2)

        await complete_pending_checks(store, project_id=P, findings=[])  # type: ignore[arg-type]

        names = [name for name, _ in store.ran]
        assert names[-2:] == [statement_name(STILL_PENDING_CYPHER), statement_name(PASS_CYPHER)], names


class TestTheHealthReadsTheNumberOfThePass:
    async def test_the_health_reads_the_number_and_the_time_off_the_project_s_state(self) -> None:
        store = _Store(states=[
            {"project_id": P, "pending": 3, "at": PASSED, "unreadable": 1, "why": "the clone is gone"},
            {"project_id": Q, "pending": 0, "at": PASSED, "unreadable": 0, "why": ""},
        ])

        healths = {h.project_id: h for h in await knowledge_review_health(store)}  # type: ignore[arg-type]

        assert (healths[P].checks_pending, healths[P].checks_pending_at) == (3, PASSED)
        assert (healths[P].checks_unreadable, healths[P].checks_unreadable_why) == (1, "the clone is gone")
        assert (healths[Q].checks_pending, healths[Q].checks_pending_at) == (0, PASSED), "a zero is a measurement"

    async def test_no_position_is_counted_by_the_health_read(self) -> None:
        store = _Store(states=[{"project_id": P, "pending": 1, "at": PASSED, "unreadable": 0, "why": ""}])

        await knowledge_review_health(store)  # type: ignore[arg-type]

        names = {name for name, _ in store.ran}
        assert "claim-review-queue:checks-pending" not in names
        assert not hasattr(claim_review_queue, "CHECKS_PENDING_CYPHER"), "the live count left the product"
        assert statement_name(CHECKS_PASS_CYPHER) in names

    async def test_a_state_an_older_writer_left_is_not_measured(self) -> None:
        """The pass's time without a number — written before KR-37 — is no number of positions."""
        store = _Store(states=[{"project_id": P, "pending": None, "at": PASSED, "unreadable": 0, "why": ""}])

        [health] = await knowledge_review_health(store)  # type: ignore[arg-type]

        assert (health.checks_pending, health.checks_pending_at) == (None, "")

    async def test_a_project_no_pass_measured_says_not_measured(self) -> None:
        health = ProjectReviewHealth(
            project_id=P, state="idle", state_reason="", waiting=0, leased=0, waiting_for_worker=0,
            waiting_to_retry=0, oldest_event_at="", oldest_cause="", latest_cause="", latest_cause_at="",
            timed_from_raise=0, verdicts=0, closed=0, failed=0,
        )

        assert (health.checks_pending, health.checks_pending_at) == (None, ""), "not measured is not zero"


def _exported(collector: KnowledgeReviewHealthCollector) -> dict[str, float]:
    registry = CollectorRegistry()
    registry.register(collector)
    samples: dict[str, float] = {}
    for line in generate_latest(registry).decode().splitlines():
        if line and not line.startswith("#"):
            name, value = line.rsplit(" ", 1)
            samples[name] = float(value)
    return samples


def _measured(project_id: str, pending: int | None) -> ProjectReviewHealth:
    return ProjectReviewHealth(
        project_id=project_id, state="idle", state_reason="", waiting=0, leased=0, waiting_for_worker=0,
        waiting_to_retry=0, oldest_event_at="", oldest_cause="", latest_cause="", latest_cause_at="",
        timed_from_raise=0, verdicts=0, closed=0, failed=0, checks_pending=pending,
        checks_pending_at=PASSED if pending is not None else "",
    )


class TestTheGaugeCarriesTheSameNumber:
    def test_the_gauge_is_the_sum_of_the_projects_a_pass_measured(self) -> None:
        collector = KnowledgeReviewHealthCollector()
        collector.observe(reading_of([_measured(P, 3), _measured(Q, None)], read_at=1.0))

        assert _exported(collector)[CHECKS_PENDING] == 3

    def test_measured_zeros_are_exported_as_zero(self) -> None:
        collector = KnowledgeReviewHealthCollector()
        collector.observe(reading_of([_measured(P, 0), _measured(Q, 0)], read_at=1.0))

        assert _exported(collector)[CHECKS_PENDING] == 0

    def test_no_project_measured_exports_no_number(self) -> None:
        collector = KnowledgeReviewHealthCollector()
        collector.observe(reading_of([_measured(P, None)], read_at=1.0))

        assert CHECKS_PENDING not in _exported(collector), "nobody counted: no number, not a zero"

    def test_the_gauge_says_its_number_is_as_of_the_last_sweep(self) -> None:
        collector = KnowledgeReviewHealthCollector()
        collector.observe(reading_of([_measured(P, 1)], read_at=1.0))
        registry = CollectorRegistry()
        registry.register(collector)

        [help_line] = [
            line for line in generate_latest(registry).decode().splitlines()
            if line.startswith(f"# HELP {CHECKS_PENDING} ")
        ]
        assert "as of each project's last sweep" in help_line
