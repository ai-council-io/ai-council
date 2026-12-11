"""ChatInbox — every message sent while its conversation is busy is answered exactly once, in order.

The defects these tests are written against are races, so each one builds the interleaving on
purpose instead of hoping a scheduler produces it: a turn ending while a message is being written
into it, a turn starting while a session is being opened for a waiting message, and a session that
cannot be had at all. The handler-level flows are in `test_a_message_while_the_turn_runs.py`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.chat_inbox import ALL_SESSIONS_BUSY, QUEUED_KIND, ChatInbox
from claude_bridge.outbox import PersistenceOutbox
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.session_manager import BridgeSession
from claude_bridge.turn_lifecycle import SESSION_EXPIRED, QueuedMessage, TurnRegistry

pytestmark = pytest.mark.asyncio

CID = "c1"


class _Runner:
    """A running CLI: takes what is said into it unless ``accepting`` is off; ``hold`` delays the write."""

    def __init__(self, *, accepting: bool = True) -> None:
        self.accepting = accepting
        self.hold: asyncio.Event | None = None
        self.heard: list[str] = []

    async def interject(self, content: str, message_id: str = "") -> bool:  # noqa: ARG002
        if self.hold is not None:
            await self.hold.wait()
        if not self.accepting:
            return False
        self.heard.append(message_id)
        return True


class _Sessions:
    def __init__(self) -> None:
        self.live: dict[str, BridgeSession] = {}

    def set_live_turn_predicate(self, predicate: Any) -> None:  # noqa: ANN401
        return None

    def get(self, ws_id: str) -> BridgeSession | None:
        return self.live.get(ws_id)

    async def unregister(self, ws_id: str) -> None:
        self.live.pop(ws_id, None)


class _Socket:
    """The sender's sessions: ``free`` answers ``free_session``; ``opening`` makes it wait first."""

    def __init__(self, primary: BridgeSession, free: BridgeSession | None) -> None:
        self.primary = primary
        self.free = free
        self.opening: asyncio.Event | None = None

    async def free_session(self) -> BridgeSession | None:
        if self.opening is not None:
            await self.opening.wait()
        return self.free


def _session(runner: _Runner, sid: str = "s1") -> BridgeSession:
    return BridgeSession(
        session_id=sid,
        auth=AuthInfo(user_id="u1", email="u@e.test"),
        project=ResolvedProject(project_id="p1", project_name="proj", project_path="/tmp/proj"),
        runner=runner,  # type: ignore[arg-type]
    )


def _message(prid: str, user: str = "u1") -> QueuedMessage:
    frame = {"type": "user_message", "content": prid, "conversation_id": CID, "prompt_request_id": prid}
    return QueuedMessage(frame, ws=None, writer=AuthInfo(user_id=user, email=f"{user}@e.test"))  # type: ignore[arg-type]


class _World:
    """A registry, an inbox, and a record of every message started as a turn."""

    def __init__(self) -> None:
        self.sessions = _Sessions()
        self.turns = TurnRegistry(self.sessions, is_parked=lambda _s: False, abandon_parked=lambda _s: None)
        self.outbox = PersistenceOutbox(":memory:")
        self.started: list[str] = []
        self.inbox = ChatInbox(self.turns, self.outbox, lambda: None, self._start, "/tmp/unused-attachments")

    def _start(self, _ws: Any, session: BridgeSession, msg: Any) -> None:  # noqa: ANN401
        self.started.append(msg["prompt_request_id"])
        self.run(session)

    def run(self, session: BridgeSession) -> None:
        """A turn of the conversation that runs until the test ends it."""
        task: asyncio.Task[Any] = asyncio.create_task(asyncio.Event().wait())
        self.sessions.live[session.session_id] = session
        self.turns.start(CID, session, task)

    async def end(self, session: BridgeSession) -> None:
        """End the session's running turn the way the bridge does: the inbox first, then the task."""
        entry = self.turns.live_turn(session)
        assert entry is not None, "no turn is running on the session"
        await self.inbox.after_turn(session, CID)
        entry.task.cancel()
        await asyncio.sleep(0)

    async def rows(self) -> list[tuple[str, str, str]]:
        return [(r.kind, r.prompt_request_id, r.content) for r in await self.outbox.peek(256)]


async def _deliver(world: _World, socket: _Socket, prid: str) -> None:
    queued = _message(prid)
    assert await world.inbox.keep(CID, queued)
    await world.inbox.deliver(CID, queued, socket)  # type: ignore[arg-type]


async def test_a_message_is_written_down_before_it_goes_anywhere() -> None:
    world = _World()
    runner = _Runner()
    session = _session(runner)
    world.run(session)

    await _deliver(world, _Socket(session, None), "b")

    assert await world.rows() == [(QUEUED_KIND, "b", "b")]
    assert runner.heard == ["b"]
    assert world.started == []


async def test_what_the_turn_never_read_runs_before_what_came_after_it() -> None:
    world = _World()
    runner = _Runner()
    session = _session(runner)
    socket = _Socket(session, None)
    world.run(session)
    await _deliver(world, socket, "b")  # said into the turn, never read
    runner.accepting = False
    await _deliver(world, socket, "c")  # the window closed: waits

    await world.end(session)
    assert world.started == ["b"]
    await world.end(session)
    assert world.started == ["b", "c"]
    await world.end(session)
    assert world.started == ["b", "c"], "a message ran twice"


async def test_a_message_said_while_its_turn_ends_runs_once() -> None:
    """The write is in flight when the turn ends: the ending turn takes the message back and
    runs it; the write then fails, and the message must not be queued a second time."""
    world = _World()
    runner = _Runner(accepting=False)
    runner.hold = asyncio.Event()
    session = _session(runner)
    socket = _Socket(session, None)
    world.run(session)

    delivering = asyncio.create_task(_deliver(world, socket, "b"))
    await asyncio.sleep(0.01)  # parked inside interject, registered as said
    await world.end(session)
    runner.hold.set()
    await delivering
    await world.end(session)

    assert world.started == ["b"]


async def test_a_message_whose_turn_ended_before_it_could_wait_runs_at_once() -> None:
    world = _World()
    session = _session(_Runner())

    await _deliver(world, _Socket(session, session), "b")

    assert world.started == ["b"]


async def test_a_turn_started_while_a_session_was_opened_takes_the_queue_instead() -> None:
    world = _World()
    session = _session(_Runner(accepting=False))
    socket = _Socket(session, _session(_Runner(), "s1~1"))
    socket.opening = asyncio.Event()

    delivering = asyncio.create_task(_deliver(world, socket, "b"))
    await asyncio.sleep(0.01)  # opening a session for the waiting message
    world.run(session)  # another message of the conversation started a turn meanwhile
    socket.opening.set()
    await delivering

    assert world.started == [], "two turns of one conversation at once"
    await world.end(session)
    assert world.started == ["b"]


async def test_a_message_no_session_can_run_is_answered_with_why() -> None:
    world = _World()
    session = _session(_Runner())

    await _deliver(world, _Socket(session, None), "b")

    (_, (kind, prid, content)) = await world.rows()
    assert (kind, prid) == ("error", "b")
    assert ALL_SESSIONS_BUSY in content
    assert "Send it again" in content
    assert world.started == []


async def test_a_turn_stopped_from_outside_closes_every_waiting_message_and_runs_none() -> None:
    world = _World()
    session = _session(_Runner(accepting=False))
    socket = _Socket(session, None)
    world.run(session)
    await _deliver(world, socket, "b")
    await _deliver(world, socket, "c")
    session.turn_stop_reason = SESSION_EXPIRED

    await world.end(session)

    errors = [(prid, content) for kind, prid, content in await world.rows() if kind == "error"]
    assert [prid for prid, _ in errors] == ["b", "c"]
    assert all(SESSION_EXPIRED in content for _, content in errors)
    assert world.started == []
    assert not world.inbox.busy(CID)


async def test_a_conversation_with_messages_waiting_is_busy_even_with_no_turn() -> None:
    """A newer message must go behind the waiting ones, never start ahead of them."""
    world = _World()
    session = _session(_Runner(accepting=False))
    socket = _Socket(session, session)
    socket.opening = asyncio.Event()

    delivering = asyncio.create_task(_deliver(world, socket, "b"))
    await asyncio.sleep(0.01)

    assert world.inbox.busy(CID)
    socket.opening.set()
    await delivering
    assert world.started == ["b"]


async def test_a_busy_conversation_names_whose_it_is() -> None:
    """The registry is the bridge's: only the person a conversation is busy for may add to it."""
    world = _World()
    session = _session(_Runner(accepting=False))
    assert world.inbox.owner(CID) is None
    world.run(session)
    assert world.inbox.owner(CID) == "u1"

    await world.end(session)
    world.inbox._queue(CID, _message("b", user="u2"))  # noqa: SLF001 — waiting, no turn: a session is being opened
    assert world.inbox.owner(CID) == "u2", "waiting messages hold the conversation for their sender"
