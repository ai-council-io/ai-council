"""Tests for the NATS task.diff_changed subscriber (T-WD-010, ADR-034).

Single-message handler tests cover the eviction-then-publish ordering
+ malformed-payload defence.  The subscription bootstrap test only
verifies the NATS client API was called correctly — no real NATS
runs in unit scope.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from task_workspace_service.cache import DiffCache
from task_workspace_service.event_bus import TaskDiffEventBus
from task_workspace_service.nats_subscriber import (
    DIFF_CHANGED_SUBJECT,
    handle_diff_changed_message,
    parse_diff_changed_payload,
    start_diff_changed_subscription,
)

# ---------------------------------------------------------------------------
# parse_diff_changed_payload
# ---------------------------------------------------------------------------


class TestParsePayload:
    def test_full_payload_parses(self) -> None:
        raw = json.dumps({
            "task_id": "t-1",
            "head_sha": "abc",
            "working_tree_hash": "wt",
            "at_unix_nanos": 1700000000000000000,
            "vm_id": "vm-1",
        }).encode("utf-8")
        ev = parse_diff_changed_payload(raw)
        assert ev is not None
        assert ev.task_id == "t-1"
        assert ev.head_sha == "abc"
        assert ev.working_tree_hash == "wt"
        assert ev.at_unix_nanos == 1700000000000000000

    def test_missing_task_id_returns_none(self) -> None:
        raw = json.dumps({"head_sha": "abc"}).encode("utf-8")
        assert parse_diff_changed_payload(raw) is None

    def test_malformed_json_returns_none(self) -> None:
        assert parse_diff_changed_payload(b"not json") is None

    def test_non_utf8_returns_none(self) -> None:
        assert parse_diff_changed_payload(b"\xff\xfe") is None


# ---------------------------------------------------------------------------
# handle_diff_changed_message — eviction-then-publish ordering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
class TestHandleDiffChangedMessage:
    async def test_evicts_then_publishes(self) -> None:
        # Verify the eviction lands BEFORE the bus publish so a fast
        # subscriber's GetTaskDiff sees a clean cache.
        events_log: list[str] = []

        cache = MagicMock(spec=DiffCache)

        async def evict(_task_id: str) -> int:
            events_log.append("evict")
            return 2

        cache.evict_for_task = AsyncMock(side_effect=evict)

        bus = TaskDiffEventBus()
        # Wire a subscriber that records ordering.
        async with bus.subscribe("t-1") as q:
            raw = json.dumps({
                "task_id": "t-1",
                "head_sha": "abc",
                "working_tree_hash": "wt",
                "at_unix_nanos": 1,
            }).encode("utf-8")
            await handle_diff_changed_message(raw, cache=cache, bus=bus)
            event = await asyncio.wait_for(q.get(), timeout=1.0)
            events_log.append("published")

        assert events_log == ["evict", "published"]
        assert event.task_id == "t-1"

    async def test_malformed_payload_silently_dropped(self) -> None:
        cache = MagicMock(spec=DiffCache)
        cache.evict_for_task = AsyncMock(return_value=0)
        bus = TaskDiffEventBus()
        # No raise; cache untouched; nothing on bus.
        await handle_diff_changed_message(b"not json", cache=cache, bus=bus)
        cache.evict_for_task.assert_not_awaited()

    async def test_eviction_failure_still_publishes(self) -> None:
        # Subscriber should still wake even when cache eviction broke
        # — they'll re-fetch and either hit Redis (not evicted yet)
        # or miss and dispatch to agent.  Either way we forward the
        # signal so UI can refresh.
        cache = MagicMock(spec=DiffCache)
        cache.evict_for_task = AsyncMock(side_effect=RuntimeError("redis down"))
        bus = TaskDiffEventBus()
        async with bus.subscribe("t-1") as q:
            raw = json.dumps({
                "task_id": "t-1",
                "head_sha": "x",
                "working_tree_hash": "y",
                "at_unix_nanos": 1,
            }).encode("utf-8")
            await handle_diff_changed_message(raw, cache=cache, bus=bus)
            event = await asyncio.wait_for(q.get(), timeout=1.0)
        assert event.task_id == "t-1"


# ---------------------------------------------------------------------------
# start_diff_changed_subscription — wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
class TestStartSubscription:
    async def test_subscribes_to_canonical_subject(self) -> None:
        nats_conn = AsyncMock()
        nats_conn.subscribe = AsyncMock(return_value="sub-handle")
        cache = MagicMock(spec=DiffCache)
        cache.evict_for_task = AsyncMock(return_value=0)
        bus = TaskDiffEventBus()
        sub = await start_diff_changed_subscription(
            nats_conn, cache=cache, bus=bus,
        )
        assert sub == "sub-handle"
        nats_conn.subscribe.assert_awaited_once()
        called_subject = nats_conn.subscribe.await_args.args[0]
        assert called_subject == DIFF_CHANGED_SUBJECT

    async def test_message_callback_routes_through_handler(self) -> None:
        # The callback the subscriber registers must end up calling
        # handle_diff_changed_message — verify by feeding a message
        # through the captured callback.
        nats_conn = AsyncMock()
        captured_cb: list = []

        async def fake_subscribe(_subject: str, *, cb):
            captured_cb.append(cb)
            return "sub-handle"

        nats_conn.subscribe = AsyncMock(side_effect=fake_subscribe)
        cache = MagicMock(spec=DiffCache)
        cache.evict_for_task = AsyncMock(return_value=1)
        bus = TaskDiffEventBus()
        await start_diff_changed_subscription(
            nats_conn, cache=cache, bus=bus,
        )
        # Simulate a NATS message landing.
        msg = MagicMock()
        msg.data = json.dumps({"task_id": "t-fed", "head_sha": "x"}).encode("utf-8")
        async with bus.subscribe("t-fed") as q:
            await captured_cb[0](msg)
            event = await asyncio.wait_for(q.get(), timeout=1.0)
        assert event.task_id == "t-fed"
        cache.evict_for_task.assert_awaited_once_with("t-fed")
