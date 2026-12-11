"""Background probe: does each external analysis source still work? (ADR-094)

SonarQube answered HTTP 401 to every scan on production for three weeks
(2026-08-28 .. 2026-09-17) while System Health read "Nothing is firing": the
connection test existed, but only as a button nobody pressed, and each analysis
merely ended "completed with errors". This loop runs the SAME probe the button and
the scanner's pre-flight use — same endpoint, same stored token — on a schedule, and
publishes the verdict for the ``ExternalAnalysisSourceNotOperational`` rule.

What it publishes, per external source (``metrics.py``):

* a stored connection        → the probe's verdict (``UP``, ``UNAUTHORIZED``, …);
* no connection, but this stack SHIPS the source (the SonarQube overlay) →
  ``NOT_CONFIGURED`` — a bundled analyzer nobody connected is a broken install;
* a malformed connection     → ``MALFORMED``;
* no connection, not shipped → no series: nothing to watch, and nothing to claim;
* the store could not be read → the series is REMOVED and the timestamp is not
  advanced. "Could not look" is never exported as a verdict in either direction; the
  staleness rule notices the silence instead.

Which sources there are, how each is probed and which the stack ships come from the
build's source table (``external_source_table``), handed in by ``main``. The loop also
publishes, once, what to do about each queue a source dispatches to when nobody polls it
(:func:`publish_unpolled_queue_remedies`).

One pass never raises: a crash here must not take the Temporal worker down with it.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable, Iterable, Mapping

import httpx
from ai_council_plugins.providers.connection_store import ReadOutcome, StoredConnection

from analysis_worker.config import settings
from analysis_worker.connection_store import read_source_connections
from analysis_worker.external_source_table import Probe, SourceTable
from analysis_worker.metrics import (
    EXTERNAL_SOURCE_BUNDLED,
    EXTERNAL_SOURCE_PROBE_TIMESTAMP,
    EXTERNAL_SOURCE_READ_FAILURES,
    EXTERNAL_SOURCE_VERDICT,
    JOB_PICKUP_REMEDY,
)

logger = logging.getLogger(__name__)

NOT_CONFIGURED = "NOT_CONFIGURED"
MALFORMED = "MALFORMED"

#: source -> the verdict label currently exported, so a change REMOVES the old series
#: instead of leaving two verdicts at 1.
_current: dict[str, str] = {}


def _export(source: str, verdict: str | None, *, judged_at: float | None) -> None:
    previous = _current.pop(source, None)
    if previous is not None and previous != verdict:
        EXTERNAL_SOURCE_VERDICT.remove(source, previous)
    if verdict is not None:
        EXTERNAL_SOURCE_VERDICT.labels(source=source, verdict=verdict).set(1)
        _current[source] = verdict
    if judged_at is not None:
        EXTERNAL_SOURCE_PROBE_TIMESTAMP.labels(source=source).set(judged_at)


async def probe_once(
    stored: Iterable[StoredConnection],
    *,
    bundled: Mapping[str, str],
    probes: Mapping[str, Probe],
    http: httpx.AsyncClient,
    now: Callable[[], float] = time.time,
) -> dict[str, str | None]:
    """Judge every source in ``stored`` and export the verdicts. Returns them."""
    verdicts: dict[str, str | None] = {}
    for source in bundled:
        EXTERNAL_SOURCE_BUNDLED.labels(source=source).set(1)
    for connection in stored:
        source = connection.source_id
        if connection.outcome is ReadOutcome.UNREADABLE:
            EXTERNAL_SOURCE_READ_FAILURES.labels(source=source).inc()
            logger.warning("source health: %s unreadable: %s", source, connection.detail)
            _export(source, None, judged_at=None)
            verdicts[source] = None
            continue
        if connection.outcome is ReadOutcome.MALFORMED:
            verdict: str | None = MALFORMED
        elif connection.config is None:
            verdict = NOT_CONFIGURED if source in bundled else None
        else:
            probe = probes.get(source)
            if probe is None or not connection.config.url:
                verdict = None
            else:
                status = await probe(
                    connection.config.url, http=http, token=connection.config.token)
                verdict = status.status
        _export(source, verdict, judged_at=now() if verdict is not None else None)
        verdicts[source] = verdict
    return verdicts


async def probe_sources(sources: SourceTable) -> dict[str, str | None]:
    """One pass over every source of the build's table: read its connection, probe, export."""
    stored = await read_source_connections(sources.source_ids())
    async with httpx.AsyncClient() as http:
        return await probe_once(stored, bundled=sources.bundled(), probes=sources.probes(), http=http)


def publish_unpolled_queue_remedies(sources: SourceTable) -> None:
    """Export, for the ``JobNotPickedUp`` alert, what to do about each queue nobody polls."""
    for queue, remedy in sources.unpolled_queues().items():
        JOB_PICKUP_REMEDY.labels(taskqueue=queue.replace("-", "_"), remedy=remedy).set(1)


async def run_source_health_loop(sources: SourceTable) -> None:
    """Probe every ``source_health_interval_s`` for the life of the process."""
    publish_unpolled_queue_remedies(sources)
    interval = max(30, settings.source_health_interval_s)
    # Replicas start together; a jitter keeps two probes from landing in one second.
    await asyncio.sleep(30 + random.uniform(0, 30))  # noqa: S311 — scheduling jitter, not crypto
    while True:
        try:
            verdicts = await probe_sources(sources)
            logger.info("source health: %s", verdicts)
        except Exception:  # noqa: BLE001 — a failed pass must not end the loop or the worker
            logger.exception("source health pass failed")
        await asyncio.sleep(interval)
