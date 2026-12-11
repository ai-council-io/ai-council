"""In-process event bus for ``WatchTaskDiff`` (T-WD-010, ADR-034).

Bridges the NATS subscriber (one connection per service) to many
concurrent ``WatchTaskDiff`` server-streaming RPC calls (one per UI
tab / MCP client).  Each subscriber gets its own ``asyncio.Queue``
so a slow consumer can't block fan-out to other subscribers — drops
on a full queue are logged but do not raise (we treat the push
channel as best-effort; consumers always have the pull path as
ground truth).

Filtering is per-task: a subscriber that called
``subscribe(task_id="t-1")`` only sees events whose payload's
``task_id`` matches.  Events for unrelated tasks are silently
skipped at the bus level — no per-RPC subscription on NATS, just
an in-process router.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

logger = logging.getLogger(__name__)


# Drop policy bound — keep recent events only when a slow subscriber
# falls behind.  Push events fire on file-watcher debounce (~hundreds
# of ms apart in worst case), so this caps memory at <1 KB per
# subscriber even if the consumer stalls for minutes.
_QUEUE_MAXSIZE = 32


@dataclass(frozen=True)
class TaskDiffChangedEvent:
    """Single push notification.  Mirrors the proto + NATS payload
    shape so downstream code (servicer, tests) can pass it around
    without re-decoding."""

    task_id: str
    head_sha: str
    working_tree_hash: str
    at_unix_nanos: int


class TaskDiffEventBus:
    """Per-task pub/sub on top of bounded asyncio queues.

    Construction is cheap; the bus is meant to live on the gRPC
    servicer for the lifetime of the service process.  Subscribers
    register and unregister via ``async with bus.subscribe(task_id)``
    so a cancelled / disconnected ``WatchTaskDiff`` always frees its
    queue.
    """

    def __init__(self) -> None:
        # task_id → set of queues (each queue belongs to one
        # WatchTaskDiff RPC call).  Multi-tab UI ⇒ multiple queues
        # for the same task_id; we fan out to all.
        self._subscribers: dict[str, set[asyncio.Queue[TaskDiffChangedEvent]]] = {}
        self._lock = asyncio.Lock()

    async def publish(self, event: TaskDiffChangedEvent) -> None:
        """Fan ``event`` out to every subscriber for ``event.task_id``.

        Slow consumers see a drop (logged) rather than backpressure
        the publisher — the NATS subscriber feeds this bus and we do
        NOT want one frozen UI tab to stall the entire push channel.
        """
        async with self._lock:
            queues = list(self._subscribers.get(event.task_id, ()))
        for q in queues:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning(
                    "TaskDiffEventBus: dropping event for task=%s, "
                    "subscriber queue full (slow consumer)",
                    event.task_id,
                )

    @asynccontextmanager
    async def subscribe(
        self, task_id: str,
    ) -> AsyncIterator[asyncio.Queue[TaskDiffChangedEvent]]:
        """Register a subscriber queue + cleanup on exit."""
        queue: asyncio.Queue[TaskDiffChangedEvent] = asyncio.Queue(
            maxsize=_QUEUE_MAXSIZE,
        )
        async with self._lock:
            self._subscribers.setdefault(task_id, set()).add(queue)
        try:
            yield queue
        finally:
            async with self._lock:
                bucket = self._subscribers.get(task_id)
                if bucket is not None:
                    bucket.discard(queue)
                    if not bucket:
                        # Drop the empty set so memory bounds with
                        # task count, not lifetime task count.
                        self._subscribers.pop(task_id, None)

    def subscriber_count(self, task_id: str) -> int:
        """Inspect helper — used by tests + future health endpoint."""
        return len(self._subscribers.get(task_id, ()))
