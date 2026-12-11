"""TurnRegistry — who owns an AI-chat turn, and what stops it.

The defect these tests exist for: a chat turn was killed 120 s after the page
that started it was left (knowledge/note/feeaf3f0ce504e2a96f24ad0fdf26c0c).
Ownership moves from the socket to the conversation, and every stop names its
cause in the record a person reads. A newer message no longer stops a turn: it
waits for it (owner decision 2026-11-10, "as in the workspace"; `test_chat_inbox.py`).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.session_manager import BridgeSession
from claude_bridge.turn_lifecycle import (
    BRIDGE_SHUTTING_DOWN,
    SESSION_EXPIRED,
    QueuedMessage,
    TurnRegistry,
)


class _Runner:
    """Runner double: records what a stop did to it."""

    def __init__(self) -> None:
        self.cancel_calls = 0
        self.resolved: list[str] = []

    async def cancel(self) -> None:
        self.cancel_calls += 1

    def resolve_pending_questions(self, answer: str = "") -> int:
        self.resolved.append(answer)
        return 0


class _Sessions:
    """SessionManager double: only what the registry may ask of it."""

    def __init__(self) -> None:
        self.live: dict[str, BridgeSession] = {}
        self.unregistered: list[str] = []
        self.busy_predicate: Any = None

    def set_live_turn_predicate(self, predicate: Any) -> None:  # noqa: ANN401
        self.busy_predicate = predicate

    def get(self, ws_id: str) -> BridgeSession | None:
        return self.live.get(ws_id)

    async def unregister(self, ws_id: str) -> None:
        self.unregistered.append(ws_id)
        self.live.pop(ws_id, None)


def _session(runner: _Runner, session_id: str = "s1") -> BridgeSession:
    return BridgeSession(
        session_id=session_id,
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
        runner=runner,  # type: ignore[arg-type]
    )


def _registry(
    sessions: _Sessions,
    *,
    parked: BridgeSession | None = None,
    abandoned: list[BridgeSession] | None = None,
) -> TurnRegistry:
    def _abandon(session: BridgeSession) -> None:
        if abandoned is not None:
            abandoned.append(session)

    return TurnRegistry(
        sessions,
        is_parked=lambda session: session is parked,
        abandon_parked=_abandon,
        stop_grace_s=0.1,
    )


async def _running_turn(sessions: _Sessions, registry: TurnRegistry, session: BridgeSession) -> asyncio.Task[None]:
    """Register a turn whose task never ends until it is cancelled."""
    task = asyncio.create_task(asyncio.sleep(3600))
    sessions.live[session.session_id] = session
    registry.start("c1", session, task)
    return task


@pytest.mark.asyncio
async def test_a_turn_is_found_by_its_conversation_and_by_its_session() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())
    turn = await _running_turn(sessions, registry, session)

    assert registry.has_live_turn(session)
    assert registry.live_for_conversation("c1") is not None
    assert registry.live_for_conversation("other") is None
    assert turn is not None


def _queued(prid: str) -> QueuedMessage:
    frame = {"type": "user_message", "content": prid, "prompt_request_id": prid}
    return QueuedMessage(frame, ws=None, writer=AuthInfo(user_id="u1", email="u@e.test"))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_what_is_said_into_a_turn_is_the_turn_s_own() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())
    assert registry.said_into(session) == {}, "no turn, nothing to have said into"

    await _running_turn(sessions, registry, session)
    registry.said_into(session)["b"] = _queued("b")

    entry = registry.live_turn(session)
    assert entry is not None and list(entry.said) == ["b"]


@pytest.mark.asyncio
async def test_a_turn_started_after_its_socket_closed_is_detached_from_birth() -> None:
    """A message that waited runs after the page is gone: its session must still be
    released when that turn ends."""
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())
    session.socket_closed = True
    turn = await _running_turn(sessions, registry, session)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0)

    assert sessions.unregistered == ["s1"]


@pytest.mark.asyncio
async def test_a_turn_ending_does_not_release_the_session_the_next_one_runs_on() -> None:
    sessions = _Sessions()
    abandoned: list[BridgeSession] = []
    registry = _registry(sessions, abandoned=abandoned)
    session = _session(_Runner())
    first = await _running_turn(sessions, registry, session)
    registry.detach_session(session)
    second = asyncio.create_task(asyncio.sleep(3600))
    registry.start("c1", session, second)  # the waiting message, started as the first one ends

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await asyncio.sleep(0)

    assert sessions.unregistered == [], "released while the next turn runs on it"
    assert abandoned == [], "the next turn's questions are not the finished one's to drop"
    assert registry.live_turn(session) is not None
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second


@pytest.mark.asyncio
async def test_a_socket_closing_detaches_its_turn_instead_of_ending_it() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    runner = _Runner()
    session = _session(runner)
    turn = await _running_turn(sessions, registry, session)

    assert registry.detach_session(session) is True

    # `cancelling()` is the synchronous fact that no cancel was REQUESTED; done()
    # alone would still be False in the instant after a cancel() call, so a
    # detach that cancels the task would slip past it.
    assert turn.cancelling() == 0, "detaching requested a cancellation"
    await asyncio.sleep(0)
    assert not turn.done(), "closing the page must not end the turn"
    assert runner.cancel_calls == 0
    assert session.socket_closed is True
    assert sessions.get("s1") is session, "the session must stay registered while its turn runs"


@pytest.mark.asyncio
async def test_detaching_a_session_without_a_turn_says_so() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())

    assert registry.detach_session(session) is False


@pytest.mark.asyncio
async def test_a_detached_turn_releases_its_session_only_when_it_ends() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())
    turn = await _running_turn(sessions, registry, session)
    registry.detach_session(session)
    await asyncio.sleep(0)  # a cancel requested by detaching would land here

    assert sessions.unregistered == [], "released before the turn even ended"

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0)  # let the done-callback run

    assert sessions.unregistered == ["s1"]


@pytest.mark.asyncio
async def test_a_turn_whose_socket_is_still_open_keeps_its_session() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())
    turn = await _running_turn(sessions, registry, session)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0)

    assert sessions.unregistered == [], "a live socket owns its session's lifetime"


@pytest.mark.asyncio
async def test_a_finished_turn_is_forgotten_and_its_parked_entry_abandoned() -> None:
    sessions = _Sessions()
    abandoned: list[BridgeSession] = []
    registry = _registry(sessions, abandoned=abandoned)
    session = _session(_Runner())
    turn = await _running_turn(sessions, registry, session)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0)

    assert not registry.has_live_turn(session)
    assert registry.live_for_conversation("c1") is None
    assert abandoned == [session]


@pytest.mark.asyncio
async def test_a_parked_session_is_not_reported_as_busy_so_the_sweep_can_take_it() -> None:
    """A turn parked on a human question has no watchdog of its own — the idle
    sweep is its only bound, so it must not be counted as a working turn."""
    sessions = _Sessions()
    session = _session(_Runner())
    registry = _registry(sessions, parked=session)
    await _running_turn(sessions, registry, session)

    assert registry.has_live_turn(session) is True
    assert registry.has_live_unparked_turn(session) is False


@pytest.mark.asyncio
async def test_shutdown_stops_every_turn_and_names_its_cause() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    runner_a = _Runner()
    runner_b = _Runner()
    session_a = _session(runner_a, session_id="a")
    session_b = _session(runner_b, session_id="b")
    turn_a = await _running_turn(sessions, registry, session_a)
    turn_b = asyncio.create_task(asyncio.sleep(3600))
    sessions.live["b"] = session_b
    registry.start("c2", session_b, turn_b)

    await registry.stop_all(BRIDGE_SHUTTING_DOWN)

    assert turn_a.cancelled() and turn_b.cancelled()
    assert session_a.turn_stop_reason == BRIDGE_SHUTTING_DOWN
    assert session_b.turn_stop_reason == BRIDGE_SHUTTING_DOWN


@pytest.mark.asyncio
async def test_a_new_turn_clears_the_reason_the_previous_one_left() -> None:
    sessions = _Sessions()
    registry = _registry(sessions)
    session = _session(_Runner())
    session.turn_stop_reason = SESSION_EXPIRED
    task: asyncio.Task[Any] = asyncio.create_task(asyncio.sleep(3600))
    sessions.live[session.session_id] = session

    registry.start("c1", session, task)

    assert session.turn_stop_reason == ""
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
