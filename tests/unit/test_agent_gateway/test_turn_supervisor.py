"""Tests for the workspace-turn lifetime owner.

The supervisor exists because a turn used to live and die with the
``DispatchToAgent`` call that started it. When a caller's deadline expired
early, the turn's stream was retired and its ``request_id → task_id`` mapping
dropped while the agent kept working — everything it produced afterwards was
unattributable and discarded, and nothing terminal was ever written, so the UI
waited forever. These tests lock the replacement contract: a dispatch call
failing is not a turn ending, and every armed turn terminalizes exactly once.

Since incident 50952b78 (2026-08-06) the budget measures **silence, not
lifetime**: an event stream keeps the turn alive indefinitely, the clock only
runs from the last event, and a turn parked on a human answer
(``permission_request`` / ``question_raised``) suspends the clock altogether.
The absolute wall-clock budget it replaced killed turns that were actively
working — including one in the very second it generated its reply.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from agent_gateway.prompt_persistence import PromptEventPersister
from agent_gateway.registry import PROMPT_EVENT_QUEUE_EOF, StreamSession
from agent_gateway.turn_supervisor import (
    TurnSupervisor,
    turn_idle_timeout_message,
)
from ai_council_proto.ai_council.agent.v1 import (
    PermissionRequestEvent,
    PromptEvent,
    QuestionRaisedEvent,
    RpcResponse,
    RunPromptResponse,
    TextDeltaEvent,
    TurnCompleteEvent,
)
from ai_council_proto.ai_council.state.v1 import (
    PromptChatEventEnvelope,
    RecordPromptEventsResponse,
)
from ai_council_shared.prompt_events import current_oneof

pytestmark = pytest.mark.asyncio


class _FakeStateClient:
    """Captures each ``RecordPromptEvents`` stream's drained envelopes."""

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


def _make() -> tuple[StreamSession, _FakeStateClient, TurnSupervisor]:
    session = StreamSession(vm_id="vm-1")
    state = _FakeStateClient()
    supervisor = session.ensure_turn_supervisor(
        lambda s: TurnSupervisor(s, PromptEventPersister(state)),
    )
    assert isinstance(supervisor, TurnSupervisor)  # noqa: S101
    return session, state, supervisor


def _kinds(state: _FakeStateClient) -> list[str]:
    return [e.event_kind for stream in state.streams for e in stream]


def _text(request_id: str, text: str) -> PromptEvent:
    return PromptEvent(
        request_id=request_id, text_delta=TextDeltaEvent(text=text),
    )


def _permission(request_id: str) -> PromptEvent:
    return PromptEvent(
        request_id=request_id,
        permission_request=PermissionRequestEvent(
            request_id="perm-1", prompt="may I rm -rf?",
        ),
    )


def _question(request_id: str) -> PromptEvent:
    return PromptEvent(
        request_id=request_id,
        question_raised=QuestionRaisedEvent(
            question_id="q-1", question="which variant?",
        ),
    )


def _terminal_response(request_id: str) -> RpcResponse:
    return RpcResponse(
        request_id=request_id,
        run_prompt=RunPromptResponse(session_id="s", final_text="done"),
    )


async def _wait_for_error(
    session: StreamSession, request_id: str, *, skip: int = 0,
) -> PromptEvent:
    """Read the armed turn's queue until its terminal ``error`` event."""
    queue = session.open_prompt_event_queue(request_id)
    for _ in range(skip):
        await asyncio.wait_for(queue.get(), timeout=2.0)
    event = await asyncio.wait_for(queue.get(), timeout=2.0)
    assert event.error is not None  # noqa: S101
    return event


class TestHappyPath:
    async def test_arm_emit_complete_persists_and_fans_out(self) -> None:
        session, state, supervisor = _make()
        future, should_forward = supervisor.attach_or_arm(
            "turn-1", "task-1", idle_timeout=60,
        )
        assert should_forward is True
        queue = session.open_prompt_event_queue("turn-1")

        await supervisor.emit("turn-1", _text("turn-1", "hi"))
        await supervisor.emit(
            "turn-1",
            PromptEvent(
                request_id="turn-1",
                turn_complete=TurnCompleteEvent(session_id="s"),
            ),
        )
        assert await supervisor.complete("turn-1", _terminal_response("turn-1"))

        assert _kinds(state) == ["text_delta", "turn_complete"]
        assert state.streams[0][0].task_id == "task-1"
        # The dispatch waiter got the agent's own terminal response.
        assert future.result() is not None
        assert current_oneof(future.result(), "payload") == "run_prompt"
        # Live subscriber saw both, then EOF.
        assert (await queue.get()).text_delta is not None
        assert (await queue.get()).turn_complete is not None
        assert await queue.get() is PROMPT_EVENT_QUEUE_EOF

    async def test_complete_stands_the_watchdog_down(self) -> None:
        _session, _state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        await supervisor.complete("turn-1", _terminal_response("turn-1"))
        assert supervisor.armed_turns == frozenset()

        # Well past the idle budget: a cancelled watchdog must not resurrect
        # the turn.
        await asyncio.sleep(0.15)
        assert supervisor.armed_turns == frozenset()

    async def test_attaching_twice_does_not_stack_watchdogs(self) -> None:
        _session, _state, supervisor = _make()
        _, first_forward = supervisor.attach_or_arm(
            "turn-1", "task-1", idle_timeout=60,
        )
        _, second_forward = supervisor.attach_or_arm(
            "turn-1", "task-1", idle_timeout=60,
        )
        assert first_forward is True
        # The re-dispatch attaches to the running turn: no second forward, no
        # second watchdog.
        assert second_forward is False
        assert len(supervisor._watchdogs) == 1  # noqa: SLF001 — identity check


class TestSilenceWatchdog:
    async def test_event_stream_keeps_the_turn_alive_past_the_budget(self) -> None:
        """The incident fix: activity, not dispatch time, feeds the clock."""
        session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.08)

        # Emit steadily for ~3x the idle budget — the absolute-budget
        # supervisor would have killed the turn mid-stream.
        for i in range(8):
            await asyncio.sleep(0.03)
            await supervisor.emit("turn-1", _text("turn-1", f"chunk-{i}"))
        assert "turn-1" in supervisor.armed_turns

        # Now the agent goes silent: only THEN does the clock run out.
        event = await _wait_for_error(session, "turn-1", skip=8)
        assert event.error is not None
        assert event.error.code == "timeout"
        assert _kinds(state) == ["text_delta"] * 8 + ["error"]
        assert supervisor.armed_turns == frozenset()

    async def test_silence_after_the_last_event_kills_the_turn(self) -> None:
        session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        queue = session.open_prompt_event_queue("turn-1")
        await supervisor.emit("turn-1", _text("turn-1", "partial"))

        event = await asyncio.wait_for(queue.get(), timeout=2.0)
        assert event.text_delta is not None
        event = await asyncio.wait_for(queue.get(), timeout=2.0)
        assert event.error is not None
        assert event.error.code == "timeout"
        assert await asyncio.wait_for(queue.get(), timeout=2.0) is (
            PROMPT_EVENT_QUEUE_EOF
        )
        assert _kinds(state) == ["text_delta", "error"]
        assert supervisor.armed_turns == frozenset()

    async def test_watchdog_survives_the_caller_hanging_up(self) -> None:
        """Nothing about the dispatch call feeds the turn's clock."""
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        # No dispatch task exists at all here — the turn still terminalizes.
        await asyncio.sleep(0.25)
        assert _kinds(state) == ["error"]


class TestIdleTimeoutMessage:
    async def test_message_is_honest_about_partial_work(self) -> None:
        """The old message lied: 'never started … safe to re-send' — for a turn
        that had been working for an hour. The new one says what happened."""
        msg = turn_idle_timeout_message(3600)
        assert "3600" in msg
        assert "silent" in msg
        # Directs the user at the diff instead of promising safety.
        assert "diff" in msg
        assert "never started" not in msg


class TestHumanWaitSuspendsTheClock:
    async def test_permission_request_suspends_the_watchdog(self) -> None:
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        await supervisor.emit("turn-1", _permission("turn-1"))

        # Many idle budgets pass; the parked turn is not killed.
        await asyncio.sleep(0.25)
        assert "turn-1" in supervisor.armed_turns
        await supervisor.complete("turn-1", _terminal_response("turn-1"))
        assert _kinds(state) == ["permission_request"]

    async def test_resume_rearms_the_clock(self) -> None:
        session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        await supervisor.emit("turn-1", _permission("turn-1"))
        await asyncio.sleep(0.15)

        supervisor.resume("turn-1")
        event = await _wait_for_error(session, "turn-1", skip=1)
        assert event.error is not None
        assert event.error.code == "timeout"
        assert _kinds(state) == ["permission_request", "error"]

    async def test_two_suspends_need_two_resumes(self) -> None:
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        await supervisor.emit("turn-1", _permission("turn-1"))
        await supervisor.emit("turn-1", _question("turn-1"))

        supervisor.resume("turn-1")
        # One answer still outstanding: the clock stays suspended.
        await asyncio.sleep(0.2)
        assert "turn-1" in supervisor.armed_turns

        supervisor.resume("turn-1")
        await asyncio.sleep(0.25)
        assert supervisor.armed_turns == frozenset()
        assert _kinds(state) == ["permission_request", "question_raised", "error"]

    async def test_cancel_turn_resume_clears_every_pending_answer(self) -> None:
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        await supervisor.emit("turn-1", _permission("turn-1"))
        await supervisor.emit("turn-1", _question("turn-1"))

        supervisor.resume("turn-1", clear_all=True)
        await asyncio.sleep(0.25)
        assert _kinds(state) == ["permission_request", "question_raised", "error"]

    async def test_resume_without_outstanding_answers_is_safe(self) -> None:
        """Drift guard: an extra resume clamps at zero, never goes negative."""
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=0.05)
        await supervisor.emit("turn-1", _permission("turn-1"))
        supervisor.resume("turn-1")
        supervisor.resume("turn-1")  # nothing left to resume
        await asyncio.sleep(0.25)
        assert _kinds(state) == ["permission_request", "error"]


class TestWaiters:
    async def test_terminalize_resolves_every_waiter(self) -> None:
        _session, _state, supervisor = _make()
        first, _ = supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        second, should_forward = supervisor.attach_or_arm(
            "turn-1", "task-1", idle_timeout=60,
        )
        assert should_forward is False

        await supervisor.terminalize("turn-1", code="timeout", message="gone silent")

        for future in (first, second):
            assert future.done()
            tombstone = future.result()
            assert isinstance(tombstone, RpcResponse)
            assert tombstone.error == "gone silent"
            assert tombstone.request_id == "turn-1"
            # Proto convention: the error response still populates the op branch.
            assert current_oneof(tombstone, "payload") == "run_prompt"

    async def test_complete_resolves_waiters_with_the_agents_response(self) -> None:
        _session, _state, supervisor = _make()
        future, _ = supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        response = _terminal_response("turn-1")

        assert await supervisor.complete("turn-1", response)
        assert future.result() is response

    async def test_complete_then_terminalize_is_a_no_op(self) -> None:
        """The natural ending wins; a late watchdog must not append a second
        terminal that would render as a spurious error under a good reply."""
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        await supervisor.emit(
            "turn-1",
            PromptEvent(
                request_id="turn-1",
                turn_complete=TurnCompleteEvent(session_id="s"),
            ),
        )
        await supervisor.complete("turn-1", _terminal_response("turn-1"))
        await supervisor.terminalize("turn-1", code="timeout", message="late")
        assert _kinds(state) == ["turn_complete"]

    async def test_terminalize_then_complete_is_a_no_op(self) -> None:
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        await supervisor.terminalize("turn-1", code="timeout", message="gone")
        assert not await supervisor.complete("turn-1", _terminal_response("turn-1"))
        assert _kinds(state) == ["error"]

    async def test_second_terminalize_is_a_no_op(self) -> None:
        _session, state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        await supervisor.terminalize("turn-1", code="timeout", message="gone")
        await supervisor.terminalize("turn-1", code="timeout", message="gone")
        assert _kinds(state) == ["error"]

    async def test_unknown_turn_is_a_no_op(self) -> None:
        _session, state, supervisor = _make()
        await supervisor.terminalize("never-armed", code="timeout", message="x")
        assert not await supervisor.complete(
            "never-armed", _terminal_response("never-armed"),
        )
        assert state.streams == []

    async def test_detach_waiter_removes_only_that_waiter(self) -> None:
        """A dispatch caller giving up must not resolve anyone else's wait."""
        _session, _state, supervisor = _make()
        leaving, _ = supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        staying, _ = supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)

        supervisor.detach_waiter("turn-1", leaving)
        await supervisor.terminalize("turn-1", code="timeout", message="gone")

        assert not leaving.done()
        assert staying.done()

    async def test_empty_request_id_resolves_with_an_error(self) -> None:
        _session, _state, supervisor = _make()
        future, should_forward = supervisor.attach_or_arm("", "task-1", idle_timeout=60)
        assert should_forward is False
        assert future.done()
        result = future.result()
        assert isinstance(result, RpcResponse)
        assert result.error != ""


class TestTerminalHistory:
    """A terminal turn stays answerable: a late re-dispatch must receive the
    outcome that already happened, not start a second worker."""

    async def test_attach_after_terminalize_returns_the_tombstone(self) -> None:
        _session, _state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        await supervisor.terminalize("turn-1", code="timeout", message="gone silent")

        future, should_forward = supervisor.attach_or_arm(
            "turn-1", "task-1", idle_timeout=60,
        )
        assert should_forward is False
        assert future.done()
        tombstone = future.result()
        assert isinstance(tombstone, RpcResponse)
        assert tombstone.error == "gone silent"

    async def test_attach_after_complete_returns_the_agents_response(self) -> None:
        _session, _state, supervisor = _make()
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        response = _terminal_response("turn-1")
        await supervisor.complete("turn-1", response)

        future, should_forward = supervisor.attach_or_arm(
            "turn-1", "task-1", idle_timeout=60,
        )
        assert should_forward is False
        assert future.result() is response

    async def test_tombstone_cap_evicts_the_oldest(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import agent_gateway.turn_supervisor as module

        monkeypatch.setattr(module, "_TOMBSTONE_CAP", 2)
        _session, _state, supervisor = _make()
        for turn_id in ("t1", "t2", "t3"):
            supervisor.attach_or_arm(turn_id, "task-1", idle_timeout=60)
            await supervisor.complete(turn_id, _terminal_response(turn_id))

        # t1 fell out of the history: attaching to it arms a brand-new turn.
        future, should_forward = supervisor.attach_or_arm(
            "t1", "task-1", idle_timeout=60,
        )
        assert should_forward is True
        assert not future.done()
        # t2 and t3 are still answerable.
        assert "t1" not in supervisor._tombstones  # noqa: SLF001
        assert len(supervisor._tombstones) == 2  # noqa: SLF001


class TestAgentGone:
    async def test_disconnect_terminalizes_every_in_flight_turn(self) -> None:
        session, state, supervisor = _make()
        first, _ = supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)
        supervisor.attach_or_arm("turn-2", "task-1", idle_timeout=60)
        queue = session.open_prompt_event_queue("turn-1")
        await supervisor.emit("turn-1", _text("turn-1", "partial"))

        await supervisor.terminalize_all_agent_gone()

        assert supervisor.armed_turns == frozenset()
        assert _kinds(state) == ["text_delta", "error", "error"]
        assert state.streams[0][-1].event_kind == "error"
        # Live readers wake up rather than hanging on a dead agent.
        assert (await queue.get()).text_delta is not None
        assert (await queue.get()).error is not None
        assert await queue.get() is PROMPT_EVENT_QUEUE_EOF
        # Dispatch waiters learn the reason instead of hanging forever.
        waiter_result = first.result()
        assert isinstance(waiter_result, RpcResponse)
        assert waiter_result.error != ""

    async def test_the_last_stream_leaving_terminalizes_orphaned_turns(
        self,
    ) -> None:
        """The agent has no way back — its unfinished turns must end.

        This used to fire on a duplicate dial too, which is wrong: a second
        dial is the agent ARRIVING. The trigger is the last stream leaving with
        nothing replacing it; ``test_reconnect_keeps_the_turn`` covers the
        other side.
        """
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=0)
        session = await registry.register("vm-1")
        state = _FakeStateClient()
        supervisor = session.ensure_turn_supervisor(
            lambda s: TurnSupervisor(s, PromptEventPersister(state)),
        )
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)

        await registry.deregister("vm-1", session)

        assert _kinds(state) == ["error"]
        assert state.streams[0][0].payload_json.find("agent_disconnected") != -1
