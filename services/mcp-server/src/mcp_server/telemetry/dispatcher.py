"""Async bounded-queue telemetry dispatcher.

Contract (see also ``packages/shared/.../mcp_middleware.py``):

- :meth:`TelemetryDispatcher.enqueue` is **non-blocking** and **never raises**.
  On queue overflow it increments ``ai_council_mcp_dispatcher_events_dropped_total``,
  logs a throttled WARNING (≤ 1 per 10s), and records the loss as a GAP.
- A background task waits for the first queued event and flushes AT ONCE, taking
  along whatever else is already queued (at most ``batch_size``). A batch is what
  piled up while the previous flush was in flight — never a timed wait, so a call's
  row reaches telemetry-service milliseconds after the call ends (2026-09-28, local
  stand, 1 986 rows over 24 h: p50 4.7 ms, p95 10.2 ms, max 567 ms, by
  ``received_at - (started_at + duration_ms)``). ``flush_interval_seconds`` bounds
  only the IDLE wait, so a pending gap report gets out with no event to carry it.
  Each flush is a single ``RecordMcpToolCallBatch`` gRPC call (convention:
  ``no-chatty-inter-service-communication``).
- A failed flush is RETRIED with backoff before anything is given up on
  (:data:`_FLUSH_ATTEMPTS`). The common failure is a telemetry-service restart,
  which the old single-attempt flush turned into a permanent loss of a whole batch.
- Whatever is lost anyway becomes a gap and travels to telemetry-service with the
  next successful flush, so the READER of the aggregate learns the numbers are
  short. The background task keeps running either way — convention:
  ``no-distributed-monolith``.
- Dev-mode: ``enabled=False`` disables the background task and turns
  :meth:`enqueue` into a no-op.

## Why losses became data (AF-94)

Every drop used to end at ``MCP_DISPATCHER_EVENTS_DROPPED_TOTAL``. That counter lives
in this process's Prometheus registry: no panel, no tool and no report built on
`mcp_tool_call` can see it, and none of them are tenant-scoped the way it would need
to be. So a week that lost half its calls looked exactly like a quiet week — the
"empty is indistinguishable from failed" inversion (AM-1.6.b) one layer upstream of
where that lesson was learned.

The counter stays (it is the right shape for alerting on rate), and the gap is what
makes the loss legible to a reader of the data itself.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_council_shared.telemetry.mcp_middleware import MCP_DISPATCHER_EVENTS_DROPPED_TOTAL
from prometheus_client import Gauge

if TYPE_CHECKING:
    from ai_council_proto.ai_council.common.v1 import Timestamp
    from ai_council_proto.ai_council.telemetry.v1 import (
        IngestGap,
        McpToolCallEvent,
        TelemetryServiceStub,
    )


logger = logging.getLogger(__name__)

#: Declared here, beside the only code that sets it, and not in `ai_council_shared`: a Gauge
#: without labels exports its initial 0 from every process that imports the module declaring
#: it, which is how a "last successful sweep" of 0 reached ten services' `/metrics` and raised
#: ten false alerts on 2026-09-15. Held by
#: `tests/unit/test_shared/test_a_shared_gauge_exports_nothing_nobody_set.py`.
MCP_DISPATCHER_QUEUE_SIZE = Gauge(
    "ai_council_mcp_dispatcher_queue_size",
    "Current depth of the telemetry dispatcher queue.",
)

_DROP_LOG_MIN_INTERVAL_SECONDS = 10.0

#: How many times one batch is offered before it is given up on. Three, because the
#: failure this exists for is a telemetry-service restart — seconds, not minutes — and
#: a single attempt turned that routine event into a permanent hole in the data. More
#: attempts would not help: past a few seconds the useful move is to keep queueing
#: (the queue holds 10 000) rather than to hold the drain loop hostage to one batch.
_FLUSH_ATTEMPTS = 3

#: Waits BETWEEN attempts, so `_FLUSH_ATTEMPTS` and this list stay one decision.
_FLUSH_BACKOFF_SECONDS = (0.5, 1.5)

#: Wall-clock allowance for draining what is still queued at shutdown. The old drain
#: stopped after `2 * batch_size` events with no word about the rest, so a busy
#: process could silently take up to 9 900 events with it. A bound is still needed —
#: shutdown cannot block forever — but it is now a TIME bound, and whatever does not
#: make it inside becomes a gap instead of vanishing.
_SHUTDOWN_DRAIN_SECONDS = 10.0

#: Reason strings. Persisted by telemetry-service, so they are a vocabulary, not
#: prose: `queue_full` the producer outran the drain, `flush_failed` the service
#: refused or was unreachable, `no_stub` telemetry was enabled without a channel,
#: `shutdown` the process stopped with events still queued.
_REASON_QUEUE_FULL = "queue_full"
_REASON_FLUSH_FAILED = "flush_failed"
_REASON_NO_STUB = "no_stub"
_REASON_SHUTDOWN = "shutdown"


@dataclass
class _Gap:
    """One accumulating hole in the record: how many, whose, and over what span."""

    reason: str
    company_id: str
    count: int = 0
    first_at: Timestamp | None = None
    last_at: Timestamp | None = None


def _ts_key(ts: Timestamp | None) -> tuple[int, int]:
    """Order two proto timestamps without converting to datetime."""
    if ts is None:
        return (0, 0)
    return (ts.seconds, ts.nanos)


class TelemetryDispatcher:
    """Fire-and-forget async batcher for ``McpToolCallEvent`` messages."""

    def __init__(
        self,
        telemetry_stub: TelemetryServiceStub | None,
        *,
        max_queue_size: int = 10_000,
        batch_size: int = 50,
        flush_interval_seconds: float = 2.0,
        enabled: bool = True,
    ) -> None:
        self._stub = telemetry_stub
        self._max_queue_size = max_queue_size
        self._batch_size = batch_size
        self._flush_interval = flush_interval_seconds
        self._enabled = enabled
        self._queue: asyncio.Queue[McpToolCallEvent] = asyncio.Queue(
            maxsize=max_queue_size,
        )
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._last_drop_log_ts: float = 0.0
        #: Keyed by (reason, company_id) — a gap is scoped to a tenant so the read
        #: path can show a company only its own missing events (ADR-041 phase 7.4).
        self._gaps: dict[tuple[str, str], _Gap] = {}

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def queue_size(self) -> int:
        size = self._queue.qsize() if self._enabled else 0
        with contextlib.suppress(Exception):
            MCP_DISPATCHER_QUEUE_SIZE.set(size)
        return size

    @property
    def pending_gap_events(self) -> int:
        """Events known lost and not yet reported. Exposed for tests and health."""
        return sum(gap.count for gap in self._gaps.values())

    # ------------------------------------------------------------------
    # enqueue — non-blocking, never raises
    # ------------------------------------------------------------------

    def enqueue(self, event: object) -> None:
        if not self._enabled:
            return
        self._stamp_event_id(event)
        try:
            self._queue.put_nowait(event)  # type: ignore[arg-type]
        except asyncio.QueueFull:
            self._note_loss([event], reason=_REASON_QUEUE_FULL)
            now = time.monotonic()
            if now - self._last_drop_log_ts >= _DROP_LOG_MIN_INTERVAL_SECONDS:
                self._last_drop_log_ts = now
                logger.warning(
                    "telemetry dispatcher queue is full (max=%d), dropping events",
                    self._max_queue_size,
                )
        except Exception:  # pragma: no cover
            logger.warning("unexpected error enqueuing telemetry event", exc_info=True)

    @staticmethod
    def _stamp_event_id(event: object) -> None:
        """Give the event its idempotency key, here and nowhere else (AF-94).

        Here because this is the chokepoint every producer already passes through:
        stamping it where the event is BUILT would mean one site per producer, and the
        one that forgets is the one whose calls get double-counted after a retry. It
        must also happen before the event is queued — a key minted at send time would
        differ on each attempt, which is the same as having none.

        An id the caller already set is left alone, so a future producer that wants to
        control its own keys can.
        """
        with contextlib.suppress(Exception):
            if not getattr(event, "event_id", ""):
                event.event_id = str(uuid.uuid4())  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # Gap accounting
    # ------------------------------------------------------------------

    def _note_loss(self, events: list[Any], *, reason: str) -> None:
        """Record events as lost, keeping the metric and the gap in step.

        Never raises: this runs on the drop path, and a bookkeeping error there would
        turn a partial loss into a total one.
        """
        if not events:
            return
        _increment_dropped(len(events), reason=reason)
        for event in events:
            try:
                company_id = getattr(event, "company_id", "") or ""
                started_at = getattr(event, "started_at", None)
                key = (reason, company_id)
                gap = self._gaps.get(key)
                if gap is None:
                    gap = _Gap(reason=reason, company_id=company_id)
                    self._gaps[key] = gap
                gap.count += 1
                if started_at is not None and _ts_key(started_at) != (0, 0):
                    if gap.first_at is None or _ts_key(started_at) < _ts_key(
                        gap.first_at,
                    ):
                        gap.first_at = started_at
                    if gap.last_at is None or _ts_key(started_at) > _ts_key(
                        gap.last_at,
                    ):
                        gap.last_at = started_at
            except Exception:  # pragma: no cover — bookkeeping must not cascade
                logger.debug("could not account for a dropped event", exc_info=True)

    def _gap_messages(self) -> list[IngestGap]:
        from ai_council_proto.ai_council.common.v1 import Timestamp  # noqa: PLC0415
        from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
            IngestGap,
        )

        return [
            IngestGap(
                reason=gap.reason,
                event_count=gap.count,
                first_at=gap.first_at or Timestamp(),
                last_at=gap.last_at or Timestamp(),
                company_id=gap.company_id,
            )
            for gap in self._gaps.values()
        ]

    # ------------------------------------------------------------------
    # Background task
    # ------------------------------------------------------------------

    async def start(self) -> None:
        if not self._enabled or self._task is not None:
            return
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(), name="telemetry-dispatcher",
        )

    async def stop(self) -> None:
        """Stop draining, then get out everything still in hand.

        Both halves matter. The drain is bounded by TIME rather than by a count, so a
        busy process does not silently abandon most of its queue; and whatever is
        still queued when the allowance runs out is recorded as a `shutdown` gap and
        sent in a final events-less batch — the one moment a gap can be reported
        without a batch to ride along with.
        """
        if not self._enabled:
            return
        self._stopping = True
        task = self._task
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            self._task = None

        deadline = time.monotonic() + _SHUTDOWN_DRAIN_SECONDS
        while not self._queue.empty() and time.monotonic() < deadline:
            batch: list[Any] = []
            while len(batch) < self._batch_size:
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            if not batch:
                break
            await self._flush(batch)

        abandoned: list[Any] = []
        while not self._queue.empty():
            try:
                abandoned.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if abandoned:
            logger.warning(
                "telemetry dispatcher stopped with %d event(s) still queued after "
                "%.0fs of draining; reporting them as a gap",
                len(abandoned), _SHUTDOWN_DRAIN_SECONDS,
            )
            self._note_loss(abandoned, reason=_REASON_SHUTDOWN)

        if self._gaps:
            # No events left to carry the report, so send it on its own. Without this
            # the last losses before a restart would never be reported at all.
            await self._flush([])

    async def _run(self) -> None:
        while not self._stopping:
            try:
                batch = await self._collect_batch()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover
                logger.warning("dispatcher batch collection failed", exc_info=True)
                continue
            if batch or self._gaps:
                await self._flush(batch)

    async def _collect_batch(self) -> list[Any]:
        """Block until at least one event is available, then drain up to batch_size."""
        batch: list[Any] = []
        try:
            first = await asyncio.wait_for(
                self._queue.get(), timeout=self._flush_interval,
            )
            batch.append(first)
        except TimeoutError:
            return []
        while len(batch) < self._batch_size:
            try:
                batch.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return batch

    async def _flush(self, batch: list[Any]) -> None:
        """Send one batch plus any outstanding gap report; retry before giving up.

        Gaps are cleared ONLY on success, and they are attached to the same request as
        the events. A separate call could succeed while the events failed, so the
        record would then claim a loss that had not happened — or, worse, clear a real
        one that had.
        """
        if self._stub is None:
            self._note_loss(batch, reason=_REASON_NO_STUB)
            return

        from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
            RecordMcpToolCallBatchRequest,
        )

        gaps = self._gap_messages()
        if not batch and not gaps:
            return

        last_error: Exception | None = None
        for attempt in range(_FLUSH_ATTEMPTS):
            try:
                await asyncio.wait_for(
                    self._stub.record_mcp_tool_call_batch(
                        RecordMcpToolCallBatchRequest(
                            events=list(batch), gaps=gaps,
                        ),
                    ),
                    timeout=5.0,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — every failure is retried alike
                last_error = exc
                if attempt < len(_FLUSH_BACKOFF_SECONDS):
                    await asyncio.sleep(_FLUSH_BACKOFF_SECONDS[attempt])
                continue
            else:
                if gaps:
                    logger.info(
                        "telemetry dispatcher reported %d previously dropped event(s)",
                        sum(gap.event_count for gap in gaps),
                    )
                    self._gaps.clear()
                return

        logger.warning(
            "telemetry flush failed after %d attempts (%d events dropped): %s",
            _FLUSH_ATTEMPTS, len(batch), last_error,
        )
        self._note_loss(batch, reason=_REASON_FLUSH_FAILED)


def _increment_dropped(count: int, *, reason: str) -> None:
    if count <= 0:
        return
    with contextlib.suppress(Exception):
        MCP_DISPATCHER_EVENTS_DROPPED_TOTAL.labels(reason=reason).inc(count)


__all__ = ["TelemetryDispatcher"]
