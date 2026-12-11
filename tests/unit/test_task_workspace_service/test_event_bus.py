"""Tests for the in-process TaskDiffEventBus (T-WD-010, ADR-034).

Pure asyncio + queue mechanics — no NATS, no gRPC.
"""
from __future__ import annotations

import asyncio

import pytest
from task_workspace_service.event_bus import (
    TaskDiffChangedEvent,
    TaskDiffEventBus,
)


def _ev(task_id: str = "t-1") -> TaskDiffChangedEvent:
    return TaskDiffChangedEvent(
        task_id=task_id,
        head_sha="abc",
        working_tree_hash="wt",
        at_unix_nanos=1700000000000000000,
    )


@pytest.mark.asyncio()
class TestTaskDiffEventBus:
    async def test_subscribe_yields_published_event(self) -> None:
        bus = TaskDiffEventBus()
        async with bus.subscribe("t-1") as q:
            await bus.publish(_ev("t-1"))
            event = await asyncio.wait_for(q.get(), timeout=1.0)
        assert event.task_id == "t-1"

    async def test_subscriber_filtered_by_task_id(self) -> None:
        bus = TaskDiffEventBus()
        async with bus.subscribe("t-1") as q1, bus.subscribe("t-2") as q2:
            await bus.publish(_ev("t-1"))
            event = await asyncio.wait_for(q1.get(), timeout=1.0)
            assert event.task_id == "t-1"
            assert q2.empty()

    async def test_multiple_subscribers_same_task_all_receive(self) -> None:
        # Multi-tab UI: two WatchTaskDiff calls for the same task.
        # Both queues see the event.
        bus = TaskDiffEventBus()
        async with bus.subscribe("t-1") as q1, bus.subscribe("t-1") as q2:
            await bus.publish(_ev("t-1"))
            ev1 = await asyncio.wait_for(q1.get(), timeout=1.0)
            ev2 = await asyncio.wait_for(q2.get(), timeout=1.0)
            assert ev1.task_id == ev2.task_id == "t-1"

    async def test_subscribe_cleans_up_on_exit(self) -> None:
        bus = TaskDiffEventBus()
        async with bus.subscribe("t-1"):
            assert bus.subscriber_count("t-1") == 1
        # Bucket fully empty → freed entirely (memory hygiene).
        assert bus.subscriber_count("t-1") == 0

    async def test_full_queue_drops_event_does_not_raise(self) -> None:
        # Slow consumer simulation: fill up to maxsize without
        # draining, then publish one more — bus must drop instead
        # of blocking the publisher.
        bus = TaskDiffEventBus()
        async with bus.subscribe("t-1") as q:
            from task_workspace_service.event_bus import _QUEUE_MAXSIZE
            for _ in range(_QUEUE_MAXSIZE):
                await bus.publish(_ev("t-1"))
            # Verify no exception on overflow.
            await bus.publish(_ev("t-1"))
            assert q.qsize() == _QUEUE_MAXSIZE

    async def test_publish_with_no_subscribers_is_noop(self) -> None:
        bus = TaskDiffEventBus()
        # No-op — must not raise.
        await bus.publish(_ev("t-orphan"))
        assert bus.subscriber_count("t-orphan") == 0
