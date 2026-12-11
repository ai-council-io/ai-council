"""The knowledge review queue's numbers reach /metrics (ADR-195, KC-2.7, R-KR-24).

The queue has no wait alarm since KC-2.21 (R-KR-35 withdrawn): a daily budget can make requests
wait by design. What is pinned:

* nothing is exported until the queue has been read once — "0 mismatched applications" is a
  measurement, and before the first read nobody has made it;
* after a read every number is exported, a healthy queue as zeros, so "measured and fine" and
  "never measured" stay apart;
* the numbers are the sums of what graph-service decided per project — the same reading
  System Health shows, not a second rule;
* a failed read keeps the previous numbers and their read time, so the age of the read is what
  `KnowledgeReviewNotWatched` judges — and the cause is in the log;
* the collector is registered on the registry graph-service serves at /metrics;
* an application whose position read back different from what was written (KC-2.7, R-KR-24) is
  counted across projects — the alarm `KnowledgeReviewApplicationMismatched` fires on it.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from graph_service import review_health_metrics
from graph_service.domain.claim_review_queue import (
    HEALTH_IDLE,
    HEALTH_ROW_FIELDS,
    HEALTH_ROWS_CYPHER,
    HEALTH_WORKING,
    ProjectReviewHealth,
)
from graph_service.review_health_metrics import (
    KnowledgeReviewHealthCollector,
    reading_of,
    watch_knowledge_review_health,
)
from prometheus_client import CollectorRegistry, generate_latest

pytestmark = pytest.mark.requirement("R-KR-24")

P, Q = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
WAITING = "ai_council_knowledge_review_requests_waiting"
FOR_WORKER = "ai_council_knowledge_review_requests_waiting_for_worker"
READ_AT = "ai_council_knowledge_review_health_read_timestamp_seconds"
MISMATCHED = "ai_council_knowledge_review_applications_mismatched"


def _health(project_id: str, **fields: Any) -> ProjectReviewHealth:  # noqa: ANN401
    values: dict[str, Any] = {
        "project_id": project_id, "state": HEALTH_IDLE, "state_reason": "", "waiting": 0, "leased": 0,
        "waiting_for_worker": 0, "waiting_to_retry": 0, "oldest_event_at": "",
        "oldest_cause": "", "latest_cause": "", "latest_cause_at": "", "timed_from_raise": 0,
        "verdicts": 0, "closed": 0, "failed": 0,
    }
    values.update(fields)
    return ProjectReviewHealth(**values)


def _exported(collector: KnowledgeReviewHealthCollector) -> dict[str, float]:
    registry = CollectorRegistry()
    registry.register(collector)
    samples: dict[str, float] = {}
    for line in generate_latest(registry).decode().splitlines():
        if line and not line.startswith("#"):
            name, value = line.rsplit(" ", 1)
            samples[name] = float(value)
    return samples


def test_nothing_is_exported_before_the_queue_was_read() -> None:
    assert _exported(KnowledgeReviewHealthCollector()) == {}


def test_a_read_queue_exports_its_sums() -> None:
    collector = KnowledgeReviewHealthCollector()
    collector.observe(reading_of([
        _health(P, state=HEALTH_WORKING, waiting=27, waiting_for_worker=4, mismatched=1),
        _health(Q, waiting=3, waiting_for_worker=1, mismatched=2),
    ], read_at=1_790_000_000.0))

    assert _exported(collector) == {
        WAITING: 30, FOR_WORKER: 5, READ_AT: 1_790_000_000.0, MISMATCHED: 3,
    }


def test_a_healthy_queue_exports_zeros_not_nothing() -> None:
    collector = KnowledgeReviewHealthCollector()
    collector.observe(reading_of([], read_at=1_790_000_000.0))

    assert _exported(collector) == {
        WAITING: 0, FOR_WORKER: 0, READ_AT: 1_790_000_000.0, MISMATCHED: 0,
    }


async def test_a_failed_read_keeps_the_last_numbers_and_says_why(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    answers: list[Any] = [
        [_health(P, waiting=2, mismatched=1)],
        RuntimeError("Neo4j is not answering"),
        asyncio.CancelledError(),
    ]

    async def read(repo: object, *, now: object = None) -> Any:  # noqa: ANN401
        del repo, now
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    clock = iter([100.0, 200.0, 300.0])
    monkeypatch.setattr(review_health_metrics, "knowledge_review_health", read)
    collector = KnowledgeReviewHealthCollector()

    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await watch_knowledge_review_health(object(), collector, interval_s=0, clock=lambda: next(clock))  # type: ignore[arg-type]

    assert _exported(collector) == {WAITING: 2, FOR_WORKER: 0, READ_AT: 100.0, MISMATCHED: 1}
    assert "Neo4j is not answering" in caplog.text


def _as_the_statement_answers(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` as `HEALTH_ROWS_CYPHER` answers them (KR-45): a record a project, each row a list of the fields the
    statement collects, in their order — read off its RETURN, not restated here."""
    collected = ", ".join(expression for _, expression in HEALTH_ROW_FIELDS)
    assert f"RETURN r.project_id AS project_id, collect([{collected}]) AS rows" in HEALTH_ROWS_CYPHER
    by_project: dict[str, list[list[Any]]] = {}
    for row in rows:
        # A key the statement does not answer would be a field the test invented; one it answers and the row
        # leaves out is a property the request does not carry — null, as Neo4j answers it.
        assert set(row) <= {"project_id", *(key for key, _ in HEALTH_ROW_FIELDS)}, sorted(row)
        by_project.setdefault(row["project_id"], []).append([row.get(key) for key, _ in HEALTH_ROW_FIELDS])
    return [{"project_id": project, "rows": collected_rows} for project, collected_rows in by_project.items()]


class _Store:
    """The store as the health read meets it: the records `HEALTH_ROWS_CYPHER` answers, and nothing
    for every other statement — no comparison, no pause, no hold, no carry."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._records = _as_the_statement_answers(rows)

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        del params
        return list(self._records) if cypher == HEALTH_ROWS_CYPHER else []


@pytest.mark.requirement("R-KR-36")
async def test_the_metric_counts_a_mark_only_while_the_rule_says_it_stands() -> None:
    """KR-21: the gauge is the sum of what the one rule decided, read through the real health read —
    a mark followed by an answer of the same project is not a request waiting for the worker."""
    stale = "2026-10-17T08:41:06+00:00"
    rows = [
        {"project_id": P, "status": "pending", "event_at": stale, "raised_at": stale, "ended_at": None,
         "waiting_for": "worker", "cause": "OutOfBandUnreached: no agent-job-worker took it",
         "cause_at": stale},
        {"project_id": P, "status": "answered", "event_at": stale, "raised_at": stale,
         "ended_at": None, "waiting_for": None, "cause": None, "cause_at": None},
        {"project_id": Q, "status": "pending", "event_at": stale, "raised_at": stale, "ended_at": None,
         "waiting_for": "worker", "cause": "no worker", "cause_at": stale},
    ]
    collector = KnowledgeReviewHealthCollector()
    clock = iter([1_790_000_000.0])

    async def once(seconds: float) -> None:
        del seconds
        raise asyncio.CancelledError

    rows[1]["ended_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    with pytest.MonkeyPatch.context() as patched, pytest.raises(asyncio.CancelledError):
        patched.setattr(review_health_metrics.asyncio, "sleep", once)
        await watch_knowledge_review_health(_Store(rows), collector, clock=lambda: next(clock))  # type: ignore[arg-type]

    exported = _exported(collector)
    assert (exported[WAITING], exported[FOR_WORKER]) == (2, 1), (
        "P's mark is followed by P's answer; Q's mark stands — nothing of Q ended"
    )


def test_graph_service_serves_the_collector_at_metrics() -> None:
    from prometheus_client import REGISTRY

    assert review_health_metrics.COLLECTOR in REGISTRY._collector_to_names  # noqa: SLF001


def test_no_wait_alarm_is_exported_since_the_queue_has_no_deadline() -> None:
    """KC-2.21: a long wait is not a fault under a daily budget, so no series counts it."""
    collector = KnowledgeReviewHealthCollector()
    collector.observe(reading_of([_health(P, waiting=5)], read_at=1.0))

    assert not [name for name in _exported(collector) if "alarm" in name]
