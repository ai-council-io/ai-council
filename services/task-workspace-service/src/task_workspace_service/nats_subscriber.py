"""NATS subscriber: ``task.diff_changed`` → cache eviction + bus publish.

T-WD-010, ADR-034 — pulls the agent-originated push event from NATS,
evicts the local diff/enrichment cache for the affected task, and
fans out into the in-process :class:`TaskDiffEventBus` so every live
``WatchTaskDiff`` stream picks it up.

Cache invalidation order is deliberate: evict FIRST, publish event
SECOND.  A subscriber that wakes immediately and re-fetches the
diff via ``GetTaskDiff`` must see a clean cache so the new identity
makes it back to disk; if we published first, a fast consumer could
race and store the stale body before our eviction landed.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from task_workspace_service.cache import DiffCache
from task_workspace_service.event_bus import (
    TaskDiffChangedEvent,
    TaskDiffEventBus,
)

logger = logging.getLogger(__name__)


# Mirrors agent-gateway's
# ``handlers.task_diff_changed.DIFF_CHANGED_SUBJECT`` — kept as a
# constant here so the two services can be reasoned about
# independently.  Drift = silent push-channel breakage.
DIFF_CHANGED_SUBJECT = "task.diff_changed"


class _NatsConn(Protocol):
    """Minimal NATS connection surface this subscriber needs."""

    async def subscribe(
        self,
        subject: str,
        cb: Callable[[object], Awaitable[None]],
    ) -> object: ...


def parse_diff_changed_payload(raw: bytes) -> TaskDiffChangedEvent | None:
    """Decode one NATS message body into a typed event.

    Returns ``None`` (with a warning log) when the payload is
    malformed — we silently skip rather than abort the subscription
    because one bad publisher should not sink the channel.
    """
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("task.diff_changed: malformed payload (%s)", exc)
        return None
    task_id = str(body.get("task_id") or "")
    if not task_id:
        logger.warning("task.diff_changed: missing task_id in payload")
        return None
    return TaskDiffChangedEvent(
        task_id=task_id,
        head_sha=str(body.get("head_sha") or ""),
        working_tree_hash=str(body.get("working_tree_hash") or ""),
        at_unix_nanos=int(body.get("at_unix_nanos") or 0),
    )


async def handle_diff_changed_message(
    raw: bytes,
    *,
    cache: DiffCache,
    bus: TaskDiffEventBus,
) -> None:
    """Single-message handler — testable in isolation.

    Idempotent on ``task_id`` — repeated identical events are OK; the
    cache eviction is a no-op when the entry is already gone, and
    bus publish just wakes subscribers (who re-fetch and find the
    same identity).
    """
    event = parse_diff_changed_payload(raw)
    if event is None:
        return
    try:
        evicted = await cache.evict_for_task(event.task_id)
    except Exception as exc:  # noqa: BLE001 — must not abort subscription
        logger.warning(
            "task.diff_changed: cache eviction failed for task=%s: %s",
            event.task_id, exc,
        )
        evicted = 0
    await bus.publish(event)
    logger.info(
        "task.diff_changed: handled task=%s evicted_keys=%d head=%s",
        event.task_id, evicted, event.head_sha,
    )


async def start_diff_changed_subscription(
    nats_conn: _NatsConn,
    *,
    cache: DiffCache,
    bus: TaskDiffEventBus,
) -> object:
    """Open the durable subscription; return the NATS subscription handle.

    Caller is responsible for unsubscribing on shutdown — the
    handle is kept on the service-level lifecycle so the
    subscription cleans up cleanly when the process exits.
    """

    async def _on_msg(msg: object) -> None:
        # nats-py's Msg has a ``data`` attribute carrying the raw
        # bytes payload; access defensively for testability with
        # plain MagicMocks.
        raw = getattr(msg, "data", b"") or b""
        await handle_diff_changed_message(raw, cache=cache, bus=bus)

    sub = await nats_conn.subscribe(DIFF_CHANGED_SUBJECT, cb=_on_msg)
    logger.info(
        "task.diff_changed: subscription opened on subject %s",
        DIFF_CHANGED_SUBJECT,
    )
    return sub
