"""Unit tests for :class:`mcp_server.telemetry.dispatcher.TelemetryDispatcher`.

Uses a fake TelemetryServiceStub that records calls (and can be configured
to raise) so we exercise the dispatcher without bringing up a real server.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from mcp_server.telemetry import dispatcher as dispatcher_module
from mcp_server.telemetry.dispatcher import TelemetryDispatcher


@dataclass
class FakeStub:
    batches: list[list[Any]] = field(default_factory=list)
    gap_reports: list[list[Any]] = field(default_factory=list)
    raise_on_call: bool = False
    #: How many of the next calls fail before the stub starts succeeding. Models the
    #: failure this dispatcher actually meets: telemetry-service restarting.
    fail_next: int = 0
    calls: int = 0

    async def record_mcp_tool_call_batch(self, request: Any) -> Any:  # noqa: ANN401
        self.calls += 1
        if self.raise_on_call or self.fail_next > 0:
            self.fail_next -= 1
            raise RuntimeError("simulated telemetry service outage")
        self.batches.append(list(request.events))
        self.gap_reports.append(list(request.gaps))
        return _FakeResponse()


class _FakeResponse:
    accepted_count = 0
    rejected_count = 0


def _make_event(session_id: str = "sess-1") -> Any:
    from ai_council_proto.ai_council.telemetry.v1 import McpToolCallEvent

    return McpToolCallEvent(session_id=session_id, tool_name="search_code")


async def test_batched_flush_on_size():
    stub = FakeStub()
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        max_queue_size=1000,
        batch_size=5,
        flush_interval_seconds=0.05,
    )
    await dispatcher.start()
    try:
        for _ in range(5):
            dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.2)
    finally:
        await dispatcher.stop()

    assert len(stub.batches) >= 1
    total = sum(len(b) for b in stub.batches)
    assert total == 5


async def test_batched_flush_on_timeout():
    stub = FakeStub()
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=50,
        flush_interval_seconds=0.05,
    )
    await dispatcher.start()
    try:
        dispatcher.enqueue(_make_event())
        dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.2)
    finally:
        await dispatcher.stop()

    total = sum(len(b) for b in stub.batches)
    assert total == 2


async def test_queue_full_drops_and_increments_metric():
    from ai_council_shared.telemetry.mcp_middleware import (
        MCP_DISPATCHER_EVENTS_DROPPED_TOTAL,
    )

    stub = FakeStub()
    # Construct a dispatcher but never start its background task so the
    # queue truly fills up.
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        max_queue_size=3,
        batch_size=50,
        flush_interval_seconds=1.0,
    )
    before = MCP_DISPATCHER_EVENTS_DROPPED_TOTAL.labels(reason="queue_full")._value.get()

    for _ in range(3):
        dispatcher.enqueue(_make_event())
    # This one overflows.
    dispatcher.enqueue(_make_event())
    dispatcher.enqueue(_make_event())

    after = MCP_DISPATCHER_EVENTS_DROPPED_TOTAL.labels(reason="queue_full")._value.get()
    assert after - before >= 2  # dropped events counted
    # Enqueue must not have raised and queue must be at its cap
    assert dispatcher.queue_size == 3


async def test_stop_flushes_remaining_buffer():
    stub = FakeStub()
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=10,
        # The enqueues below run with no await between them, so the drain task is
        # cancelled by stop() before it ever runs: stop() is what flushes. The
        # interval holds nothing back — it bounds only an idle wait.
        flush_interval_seconds=10.0,
    )
    await dispatcher.start()
    try:
        dispatcher.enqueue(_make_event())
        dispatcher.enqueue(_make_event())
    finally:
        await dispatcher.stop()

    total = sum(len(b) for b in stub.batches)
    assert total == 2


async def test_flush_failure_increments_drop_metric_and_does_not_raise(monkeypatch):
    from ai_council_shared.telemetry.mcp_middleware import (
        MCP_DISPATCHER_EVENTS_DROPPED_TOTAL,
    )

    monkeypatch.setattr(dispatcher_module, "_FLUSH_BACKOFF_SECONDS", (0.0, 0.0))
    stub = FakeStub(raise_on_call=True)
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=2,
        flush_interval_seconds=0.05,
    )
    before = MCP_DISPATCHER_EVENTS_DROPPED_TOTAL.labels(reason="flush_failed")._value.get()

    await dispatcher.start()
    try:
        dispatcher.enqueue(_make_event())
        dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.2)
    finally:
        await dispatcher.stop()

    after = MCP_DISPATCHER_EVENTS_DROPPED_TOTAL.labels(reason="flush_failed")._value.get()
    assert after - before >= 2


# ---------------------------------------------------------------------------
# Losing events is allowed; losing them SILENTLY is not (AF-94)
# ---------------------------------------------------------------------------


async def test_a_restart_shaped_failure_costs_nothing(monkeypatch):
    """Two failures then success must deliver every event, not drop the batch.

    This is the failure the dispatcher actually meets — telemetry-service restarting
    takes seconds — and the single-attempt flush turned each one into a permanent
    hole. Asserted on what ARRIVED, not on the retry count: counting attempts would
    pass on code that retried and then threw the batch away anyway.
    """
    monkeypatch.setattr(dispatcher_module, "_FLUSH_BACKOFF_SECONDS", (0.0, 0.0))
    stub = FakeStub(fail_next=2)
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=10,
        flush_interval_seconds=0.05,
    )
    await dispatcher.start()
    try:
        dispatcher.enqueue(_make_event())
        dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.3)
    finally:
        await dispatcher.stop()

    assert sum(len(b) for b in stub.batches) == 2
    assert dispatcher.pending_gap_events == 0, "nothing was actually lost"


async def test_what_is_lost_is_reported_with_the_next_successful_flush(monkeypatch):
    """The control case for the test above: a loss that really happens becomes data.

    A Prometheus counter is invisible to every reader of `mcp_tool_call`, so the loss
    has to travel to the same database the numbers come from — otherwise a week that
    lost half its calls reads as a quiet week.
    """
    monkeypatch.setattr(dispatcher_module, "_FLUSH_BACKOFF_SECONDS", (0.0, 0.0))
    stub = FakeStub(raise_on_call=True)
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=2,
        flush_interval_seconds=0.05,
    )
    await dispatcher.start()
    try:
        dispatcher.enqueue(_make_event())
        dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.3)
        assert dispatcher.pending_gap_events == 2, "the loss was not recorded at all"

        stub.raise_on_call = False
        dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.3)
    finally:
        await dispatcher.stop()

    reported = [gap for report in stub.gap_reports for gap in report]
    assert sum(gap.event_count for gap in reported) == 2
    assert {gap.reason for gap in reported} == {"flush_failed"}
    assert dispatcher.pending_gap_events == 0, "a reported gap must not be resent"


async def test_a_gap_is_kept_until_it_is_actually_delivered(monkeypatch):
    """Clearing on send rather than on success would erase the record of a real loss."""
    monkeypatch.setattr(dispatcher_module, "_FLUSH_BACKOFF_SECONDS", (0.0, 0.0))
    stub = FakeStub(raise_on_call=True)
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=2,
        flush_interval_seconds=0.05,
    )
    await dispatcher.start()
    try:
        dispatcher.enqueue(_make_event())
        await asyncio.sleep(0.3)
        first = dispatcher.pending_gap_events
        await asyncio.sleep(0.3)
    finally:
        await dispatcher.stop()

    assert first >= 1
    assert dispatcher.pending_gap_events >= first


async def test_shutdown_drains_more_than_two_batches(monkeypatch):
    """The old drain stopped at `2 * batch_size` and said nothing about the rest.

    With batch_size 10 that silently abandoned 30 of 50 events on every stop; at the
    production size it was up to 9 900. Whatever still does not make it is a gap now,
    so the two halves are asserted together: what arrived plus what was declared lost
    must account for every event.
    """
    monkeypatch.setattr(dispatcher_module, "_FLUSH_BACKOFF_SECONDS", (0.0, 0.0))
    stub = FakeStub()
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=10,
        # As above: the drain task never runs before stop() cancels it, so the whole
        # queue is left to stop()'s drain.
        flush_interval_seconds=10.0,
    )
    await dispatcher.start()
    try:
        for _ in range(50):
            dispatcher.enqueue(_make_event())
    finally:
        await dispatcher.stop()

    delivered = sum(len(b) for b in stub.batches)
    assert delivered + dispatcher.pending_gap_events == 50
    assert delivered == 50, f"only {delivered} of 50 events survived shutdown"


async def test_a_gap_with_no_events_left_still_gets_out(monkeypatch):
    """Piggybacking has one hole, and graceful shutdown is where it is closed.

    A gap rides the next successful flush — but if the process stops before another
    event happens, there is no next flush. `stop()` therefore sends an events-less
    batch rather than taking the record of the loss with it.
    """
    monkeypatch.setattr(dispatcher_module, "_FLUSH_BACKOFF_SECONDS", (0.0, 0.0))
    stub = FakeStub(raise_on_call=True)
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        batch_size=2,
        flush_interval_seconds=0.05,
    )
    await dispatcher.start()
    dispatcher.enqueue(_make_event())
    await asyncio.sleep(0.3)
    stub.raise_on_call = False
    await dispatcher.stop()

    reported = [gap for report in stub.gap_reports for gap in report]
    assert sum(gap.event_count for gap in reported) == 1
    assert stub.batches[-1] == [], "the final report should carry no events"


async def test_an_overflow_gap_names_the_tenant_that_lost_the_event():
    """A gap is tenant-scoped, because the panel that shows it is (ADR-041 phase 7.4).

    An untagged count would either be hidden from everyone or shown to everyone; the
    dispatcher already has the company on the event, so it keeps it.
    """
    stub = FakeStub()
    dispatcher = TelemetryDispatcher(
        stub,  # type: ignore[arg-type]
        max_queue_size=1,
        batch_size=50,
        flush_interval_seconds=1.0,
    )
    dispatcher.enqueue(_make_event())
    overflowing = _make_event()
    overflowing.company_id = "11111111-2222-3333-4444-555555555555"
    dispatcher.enqueue(overflowing)

    gaps = dispatcher._gap_messages()  # noqa: SLF001 — the wire form is the subject
    assert [(g.reason, g.company_id, g.event_count) for g in gaps] == [
        ("queue_full", "11111111-2222-3333-4444-555555555555", 1),
    ]


async def test_disabled_dispatcher_is_noop():
    stub = FakeStub()
    dispatcher = TelemetryDispatcher(stub, enabled=False)  # type: ignore[arg-type]
    await dispatcher.start()  # must not raise
    for _ in range(100):
        dispatcher.enqueue(_make_event())
    await dispatcher.stop()
    assert stub.batches == []
    assert dispatcher.queue_size == 0
