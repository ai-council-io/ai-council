"""The knowledge review queue's numbers on /metrics: what waits, and an application that did not read
back as written (ADR-195, KC-2.7, R-KR-24). The queue has no wait alarm (KC-2.21).

## What this does NOT do

It exports nothing until graph-service has read the queue once: "0 mismatched applications" is a
measurement, and before the first read nobody has made it. Which project waits, and why, is not
here — a label would have to carry the run's sentence; System Health section 07 reads both from
the same `GetKnowledgeReviewHealth` this module reads.

The queue is read on a timer, not at scrape, because the read is an asynchronous Neo4j query and a
collector runs synchronously in the event loop that serves /metrics. A timer's last reading
outlives the timer, so the read time is exported beside the numbers: when a read fails the previous
numbers stay — a mismatched application still does — and the read time stops moving,
which `KnowledgeReviewNotWatched` (prometheus-rules/knowledge_review.yml) reports. That rule is
also what notices a watcher that was never started: its read time is then absent.

The numbers are sums over every project of what `knowledge_review_health` decided per project —
the one rule, not a second copy of it. One of them is not of this read's moment: the positions still
naming code never compared are each project's last sweep's count (KR-37), summed over the projects a
sweep counted, and not exported at all while none was — a zero would say "counted, none".
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from prometheus_client import REGISTRY
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from graph_service.domain.claim_review_queue import ProjectReviewHealth, knowledge_review_health

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: Seconds between two reads; the read of a queue ten times the largest measured took 1.3 s
#: (2026-10-01).
READ_INTERVAL_S = 60.0

_FAMILIES = (
    ("ai_council_knowledge_review_requests_waiting",
     "Knowledge review requests waiting for a verdict, across projects, at the last read."),
    ("ai_council_knowledge_review_requests_waiting_for_worker",
     "Waiting requests whose last run could not reach a reviewer and no run of the project has "
     "reached one since, at the last read."),
    ("ai_council_knowledge_review_health_read_timestamp_seconds",
     "Unix time of the last successful read of the knowledge review queue."),
    ("ai_council_knowledge_review_applications_mismatched",
     "Applied verdicts whose position read back different from what was written (R-KR-24)."),
    ("ai_council_knowledge_review_checks_pending",
     "Live positions whose check names code never compared, as of each project's last sweep (KR-14, KR-37); "
     "projects no sweep has counted are not in the sum."),
)


@dataclass(frozen=True)
class QueueReading:
    """The queue as one read saw it."""

    read_at: float
    waiting: int
    waiting_for_worker: int
    mismatched: int = 0
    #: None while no project's sweep has counted its positions (KR-37): not exported, never 0.
    checks_pending: int | None = None


def reading_of(healths: Sequence[ProjectReviewHealth], *, read_at: float) -> QueueReading:
    counted = [h.checks_pending for h in healths if h.checks_pending is not None]
    return QueueReading(
        read_at=read_at,
        waiting=sum(h.waiting for h in healths),
        waiting_for_worker=sum(h.waiting_for_worker for h in healths),
        mismatched=sum(h.mismatched for h in healths),
        checks_pending=sum(counted) if counted else None,
    )


class KnowledgeReviewHealthCollector(Collector):
    """Serves the last reading; serves nothing before the first."""

    def __init__(self) -> None:
        self._reading: QueueReading | None = None

    def observe(self, reading: QueueReading) -> None:
        # One reference swap: a scrape sees the previous reading or this one, never a mix.
        self._reading = reading

    def describe(self) -> Iterator[GaugeMetricFamily]:
        # Declared so the registry reserves the names without a reading to collect.
        for name, documentation in _FAMILIES:
            yield GaugeMetricFamily(name, documentation)

    def collect(self) -> Iterator[GaugeMetricFamily]:
        reading = self._reading
        if reading is None:
            return
        values = (
            reading.waiting, reading.waiting_for_worker, reading.read_at,
            reading.mismatched, reading.checks_pending,
        )
        for (name, documentation), value in zip(_FAMILIES, values, strict=True):
            if value is not None:
                yield GaugeMetricFamily(name, documentation, value=value)


#: The one collector graph-service's /metrics serves (`ai_council_shared.metrics.metrics_route`
#: renders the default registry).
COLLECTOR = KnowledgeReviewHealthCollector()
REGISTRY.register(COLLECTOR)


async def watch_knowledge_review_health(
    repo: Neo4jRepository,
    collector: KnowledgeReviewHealthCollector = COLLECTOR,
    *,
    interval_s: float = READ_INTERVAL_S,
    clock: Callable[[], float] = time.time,
) -> None:
    """Read the queue every `interval_s` for as long as graph-service runs."""
    while True:
        try:
            healths = await knowledge_review_health(repo)
        except Exception:
            logger.warning(
                "Reading the knowledge review queue for /metrics failed; the last reading stays and "
                "its read time stops moving", exc_info=True,
            )
        else:
            collector.observe(reading_of(healths, read_at=clock()))
        await asyncio.sleep(interval_s)
