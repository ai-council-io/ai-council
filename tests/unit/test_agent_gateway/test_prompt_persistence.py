"""Tests for the agent-gateway server-side chat-history persister.

The persister is the fix for the structural bug where chat persistence lived
in the api-gateway WebSocket handler and died the moment the browser tab
closed / refreshed / idled mid-turn — losing the turn's tool calls, reads and
edits. Persistence now runs at the agent-gateway, which sees every PromptEvent
the instant the agent emits it, independent of any UI socket.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from agent_gateway import prompt_persistence
from agent_gateway.prompt_persistence import PromptEventPersister
from ai_council_proto.ai_council.agent.v1 import (
    ModelTokens,
    PromptEvent,
    TextDeltaEvent,
    TokenUsage,
    ToolStartEvent,
    TurnCompleteEvent,
)
from ai_council_proto.ai_council.state.v1 import (
    PromptChatEventEnvelope,
    RecordPromptEventsResponse,
)


class _FakeStateClient:
    """Captures each RecordPromptEvents stream's drained envelopes."""

    def __init__(self) -> None:
        self.streams: list[list[PromptChatEventEnvelope]] = []

    async def record_prompt_events(
        self, request_iterator: AsyncIterator[PromptChatEventEnvelope],
    ) -> RecordPromptEventsResponse:
        captured: list[PromptChatEventEnvelope] = []
        async for env in request_iterator:
            captured.append(env)
        self.streams.append(captured)
        return RecordPromptEventsResponse(rows_persisted=len(captured))


def _text(req: str, text: str) -> PromptEvent:
    return PromptEvent(request_id=req, text_delta=TextDeltaEvent(text=text))


@pytest.mark.asyncio
class TestPromptEventPersister:
    async def test_persists_events_scoped_to_task_with_empty_user(self) -> None:
        client = _FakeStateClient()
        persister = PromptEventPersister(client)

        persister.record("task-1", "req-1", _text("req-1", "hi"))
        persister.record(
            "task-1", "req-1",
            PromptEvent(
                request_id="req-1",
                tool_start=ToolStartEvent(tool_use_id="t", tool="Read", input_json="{}"),
            ),
        )
        await persister.close("req-1")

        assert len(client.streams) == 1
        envs = client.streams[0]
        assert [e.event_kind for e in envs] == ["text_delta", "tool_start"]
        # task scopes the rows; user_id is derived server-side by state-service.
        assert envs[0].task_id == "task-1"
        assert envs[0].user_id == ""
        assert envs[0].prompt_request_id == "req-1"
        assert json.loads(envs[0].payload_json)["text"] == "hi"

    async def test_turn_complete_payload_carries_its_tokens(self) -> None:
        """The row the budget sums: tokens by model and kind, no price (owner decision 2026-10-28)."""
        client = _FakeStateClient()
        persister = PromptEventPersister(client)
        usage = TokenUsage(reported=True, models=[ModelTokens(model="claude-sonnet-5-5", output_tokens=5)])
        persister.record(
            "task-1", "r",
            PromptEvent(
                request_id="r",
                turn_complete=TurnCompleteEvent(session_id="s", duration_ms=10, usage=usage),
            ),
        )
        await persister.close("r")
        payload = json.loads(client.streams[0][0].payload_json)
        assert payload["tokens"]["models"][0]["output_tokens"] == 5 and "cost_usd" not in payload

    async def test_no_task_id_skips_persistence(self) -> None:
        """Without a task scope (mapping missing / non-workspace op) the
        persister must NOT open a stream — state-service locks the (task,
        user) scope on the first envelope and would reject an empty one."""
        client = _FakeStateClient()
        persister = PromptEventPersister(client)
        persister.record("", "req-1", _text("req-1", "hi"))
        await persister.close("req-1")
        assert client.streams == []

    async def test_independent_streams_per_request_id(self) -> None:
        client = _FakeStateClient()
        persister = PromptEventPersister(client)
        persister.record("task-1", "rA", _text("rA", "a"))
        persister.record("task-2", "rB", _text("rB", "b"))
        await persister.close_all()
        assert len(client.streams) == 2
        seen = {envs[0].task_id for envs in client.streams}
        assert seen == {"task-1", "task-2"}

    async def test_terminal_event_never_dropped_on_queue_full(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When the persist queue is full (slow state-service), a terminal
        turn_complete must NOT be dropped — its loss would leave the turn
        perpetually "running" on reload. An older event is evicted instead."""
        monkeypatch.setattr(prompt_persistence, "_QUEUE_MAXSIZE", 2)
        release = asyncio.Event()

        class _BlockingClient:
            def __init__(self) -> None:
                self.captured: list[object] = []

            async def record_prompt_events(
                self, request_iterator: AsyncIterator[PromptChatEventEnvelope],
            ) -> RecordPromptEventsResponse:
                await release.wait()  # hold the drain so the queue fills
                async for env in request_iterator:
                    self.captured.append(env)
                return RecordPromptEventsResponse(rows_persisted=len(self.captured))

        client = _BlockingClient()
        persister = PromptEventPersister(client)
        # Fill past the (patched) cap of 2 with text deltas — drain is blocked.
        for i in range(5):
            persister.record("task-1", "r", _text("r", f"d{i}"))
        # The terminal arrives while the queue is full — it must survive.
        persister.record(
            "task-1", "r",
            PromptEvent(
                request_id="r",
                turn_complete=TurnCompleteEvent(session_id="s", duration_ms=0),
            ),
        )
        release.set()
        await asyncio.sleep(0.05)  # let the drain consume the queued events
        await persister.close("r")

        kinds = [e.event_kind for e in client.captured]  # type: ignore[attr-defined]
        assert "turn_complete" in kinds  # terminal preserved despite QueueFull
        assert kinds.count("text_delta") < 5  # older deltas were evicted/dropped


class _SlowStateClient:
    """A state-service that takes ``per_event`` seconds to write each row.

    ``finished`` is set only when the stream ENDED — the iterator ran out — which is
    what makes state-service flush its trailing text buffer and answer. A stream that
    was cancelled instead records ``cancelled`` and never finishes.
    """

    def __init__(self, per_event: float, *, never_reads: bool = False) -> None:
        self.per_event = per_event
        self.never_reads = never_reads
        self.captured: list[PromptChatEventEnvelope] = []
        self.finished = asyncio.Event()
        self.cancelled = False

    async def record_prompt_events(
        self, request_iterator: AsyncIterator[PromptChatEventEnvelope],
    ) -> RecordPromptEventsResponse:
        try:
            if self.never_reads:
                await asyncio.Event().wait()
            async for env in request_iterator:
                await asyncio.sleep(self.per_event)
                self.captured.append(env)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        self.finished.set()
        return RecordPromptEventsResponse(rows_persisted=len(self.captured))


def _turn(persister: PromptEventPersister, fillers: int) -> None:
    """One turn's events: ``fillers`` tool starts, then its terminal."""
    for i in range(fillers):
        persister.record(
            "task-1", "r",
            PromptEvent(
                request_id="r",
                tool_start=ToolStartEvent(tool_use_id=f"t{i}", tool="Read", input_json="{}"),
            ),
        )
    persister.record(
        "task-1", "r",
        PromptEvent(
            request_id="r",
            turn_complete=TurnCompleteEvent(session_id="s", duration_ms=0),
        ),
    )


class TestAClosingTurnKeepsItsHistory:
    """Closing a turn must never be what loses its history (ADR-043 I1, I3).

    Measured on the local stand, 2026-09-23: a 607-row turn took 3.7-4.2 s to write
    (three smoke tasks left behind, ``chat_messages.created_at`` spans), against a close
    that waited 5 s and then CANCELLED the write with every error suppressed and nothing
    logged. A slower state-service loses the tail of the turn — its terminal row first,
    because the terminal is the last thing queued — and no log line says so.
    """

    async def test_a_write_slower_than_the_close_wait_still_lands_whole(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(prompt_persistence, "_CLOSE_TIMEOUT_SECONDS", 0.05)
        client = _SlowStateClient(per_event=0.02)
        persister = PromptEventPersister(client)
        _turn(persister, fillers=20)  # 21 rows x 20 ms = 0.42 s, far past the 50 ms wait

        with caplog.at_level("WARNING", logger=prompt_persistence.__name__):
            await persister.close("r")
            # The close is bounded — it is on the agent's inbound frame loop…
            assert not client.finished.is_set()
            # …but the write it could not wait for is not thrown away.
            await asyncio.wait_for(client.finished.wait(), timeout=5)

        kinds = [e.event_kind for e in client.captured]
        assert kinds == ["tool_start"] * 20 + ["turn_complete"]
        assert not client.cancelled
        assert "still being written" in caplog.text, caplog.text

    async def test_a_queue_full_when_the_turn_closes_still_ends_the_stream(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The case the terminal-eviction rule exists for is the case the close then broke.

        A terminal that arrived at a FULL queue is kept by evicting an older event, so the
        queue is still full when the turn's response lands and the close runs. The close's
        end-of-stream marker then could not be queued, the write drained what it had and
        waited for a marker that never came, and the close cancelled it: the stream never
        ended, so state-service never flushed the turn.
        """
        monkeypatch.setattr(prompt_persistence, "_QUEUE_MAXSIZE", 2)
        monkeypatch.setattr(prompt_persistence, "_CLOSE_TIMEOUT_SECONDS", 0.05)
        client = _SlowStateClient(per_event=0.03)
        persister = PromptEventPersister(client)
        _turn(persister, fillers=1)  # exactly fills the patched queue of 2

        await persister.close("r")
        await asyncio.wait_for(client.finished.wait(), timeout=5)

        assert [e.event_kind for e in client.captured] == ["tool_start", "turn_complete"]
        assert not client.cancelled

    async def test_a_write_that_never_finishes_is_given_up_out_loud(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The write has no deadline of its own (a client stream), so waiting is bounded
        here — and giving up names how much never reached history."""
        monkeypatch.setattr(prompt_persistence, "_CLOSE_TIMEOUT_SECONDS", 0.02)
        monkeypatch.setattr(prompt_persistence, "_DRAIN_GIVE_UP_SECONDS", 0.1)
        client = _SlowStateClient(per_event=0, never_reads=True)
        persister = PromptEventPersister(client)
        _turn(persister, fillers=3)

        with caplog.at_level("WARNING", logger=prompt_persistence.__name__):
            await persister.close("r")
            for _ in range(100):
                if client.cancelled:
                    break
                await asyncio.sleep(0.01)

        assert client.cancelled
        errors = [r for r in caplog.records if r.levelname == "ERROR"]
        assert errors, caplog.text
        assert "4 event(s) never reached history" in errors[0].getMessage()

    async def test_a_prompt_write_is_waited_for_and_says_nothing(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Control: the healthy case is untouched — the close returns with the turn written."""
        client = _SlowStateClient(per_event=0)
        persister = PromptEventPersister(client)
        _turn(persister, fillers=5)

        with caplog.at_level("WARNING", logger=prompt_persistence.__name__):
            await persister.close("r")

        assert client.finished.is_set()
        assert len(client.captured) == 6
        assert caplog.text == ""
