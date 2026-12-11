"""Tests for ``WatchTaskDiff`` server-streaming RPC (T-WD-010, ADR-034)."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.task_workspace.v1 import WatchTaskDiffRequest
from grpclib.const import Status as GRPCStatus
from task_workspace_service.cache import DiffCache, diff_cache_key
from task_workspace_service.event_bus import (
    TaskDiffChangedEvent,
    TaskDiffEventBus,
)
from task_workspace_service.servicer import TaskWorkspaceServiceImpl


def _ev(task_id: str = "t-1") -> TaskDiffChangedEvent:
    return TaskDiffChangedEvent(
        task_id=task_id,
        head_sha="abc1234",
        working_tree_hash="wt5678",
        at_unix_nanos=1700000000000000000,
    )


def _make_servicer(*, bus: TaskDiffEventBus) -> TaskWorkspaceServiceImpl:
    repo = MagicMock()
    cache = MagicMock(spec=DiffCache)
    return TaskWorkspaceServiceImpl(repo, cache, event_bus=bus)


@pytest.mark.asyncio()
class TestWatchTaskDiff:
    async def test_yields_event_after_publish(self) -> None:
        bus = TaskDiffEventBus()
        servicer = _make_servicer(bus=bus)

        async def consumer():
            async for event in servicer.watch_task_diff(
                WatchTaskDiffRequest(task_id="t-1"),
            ):
                return event
            return None

        # Start the consumer, give it a tick to hit the queue.get,
        # then publish.
        task = asyncio.create_task(consumer())
        # Wait until the subscriber is registered before publishing —
        # otherwise the event is dropped (no listeners).
        for _ in range(10):
            if bus.subscriber_count("t-1") == 1:
                break
            await asyncio.sleep(0.01)
        await bus.publish(_ev("t-1"))
        event = await asyncio.wait_for(task, timeout=1.0)
        assert event is not None
        assert event.event_type == "DIFF_CHANGED"
        assert event.head_sha == "abc1234"
        assert event.working_tree_hash == "wt5678"
        assert event.at_unix_nanos == 1700000000000000000
        # Etag is the cache key the next pull should send back as
        # If-None-Match — verify it matches what diff_cache_key produces.
        assert event.etag == diff_cache_key("t-1", "abc1234", "wt5678")

    async def test_filters_by_task_id(self) -> None:
        # Event for another task must not wake this stream.
        bus = TaskDiffEventBus()
        servicer = _make_servicer(bus=bus)

        async def consumer():
            async for event in servicer.watch_task_diff(
                WatchTaskDiffRequest(task_id="t-1"),
            ):
                return event
            return None

        task = asyncio.create_task(consumer())
        for _ in range(10):
            if bus.subscriber_count("t-1") == 1:
                break
            await asyncio.sleep(0.01)
        await bus.publish(_ev("t-OTHER"))
        # Wait a little; consumer should still be pending.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def test_missing_task_id_invalid_argument(self) -> None:
        bus = TaskDiffEventBus()
        servicer = _make_servicer(bus=bus)

        async def consumer():
            async for _ in servicer.watch_task_diff(
                WatchTaskDiffRequest(task_id=""),
            ):
                pass

        with pytest.raises(grpclib.GRPCError) as exc_info:
            await consumer()
        assert exc_info.value.status == GRPCStatus.INVALID_ARGUMENT

    async def test_subscription_cleaned_up_on_cancel(self) -> None:
        # Disconnect (cancel the consumer) → subscriber count drops to 0.
        bus = TaskDiffEventBus()
        servicer = _make_servicer(bus=bus)

        async def consumer():
            async for _event in servicer.watch_task_diff(
                WatchTaskDiffRequest(task_id="t-1"),
            ):
                pass

        task = asyncio.create_task(consumer())
        for _ in range(10):
            if bus.subscriber_count("t-1") == 1:
                break
            await asyncio.sleep(0.01)
        assert bus.subscriber_count("t-1") == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Cleanup is async; give the cancellation handler a tick to
        # release the subscribe context.
        for _ in range(10):
            if bus.subscriber_count("t-1") == 0:
                break
            await asyncio.sleep(0.01)
        assert bus.subscriber_count("t-1") == 0
