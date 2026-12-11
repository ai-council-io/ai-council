"""Who owns an AI-chat turn: its conversation, not the socket that asked for it.

A turn outlives the connection that started it — leaving the page, reloading, or
opening the same chat in another tab must not end the answer (ADR-043, I1: the
socket is a best-effort sink). This registry holds one live turn per
conversation and per session, so a turn can be found after its socket is gone,
stopped with a named cause, and its session released only when it ends.

A message sent while its conversation's turn runs does not stop that turn: it is
said into it (``ActiveTurn.said``, until the CLI starts reading it) or waits as
the next turn (``chat_inbox.ChatInbox``) — the same as a workspace task.

What it does NOT do: it does not decide that a turn is wedged. A working turn is
bounded by the runner's own stdout watchdog (silence, not lifetime); a turn
parked on a human question has no watchdog of its own and is bounded by the
session idle sweep — which is why `has_live_unparked_turn()` reports a parked
turn as NOT busy. It also writes no terminal row: the turn writes its own, with
the cause recorded here on the session (`BridgeSession.turn_stop_reason`).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from claude_bridge.attachments import attachment_descriptors

if TYPE_CHECKING:
    from claude_bridge.auth import AuthInfo
    from claude_bridge.protocol import UserMessageMessage
    from claude_bridge.session_manager import BridgeSession


class SessionRegistry(Protocol):
    """What the registry needs of the sessions: look one up, release it, and say
    which are busy (so the idle sweep leaves running turns alone)."""

    def set_live_turn_predicate(self, predicate: Callable[[BridgeSession], bool]) -> None: ...

    def get(self, ws_id: str) -> BridgeSession | None: ...

    async def unregister(self, ws_id: str) -> None: ...


# Why a turn was stopped from outside. These reach the terminal row a person
# reads, so each names a cause they can act on — never "interrupted".
BRIDGE_SHUTTING_DOWN = "the chat bridge is shutting down"
SESSION_EXPIRED = "the session expired"

#: Wait for a stopped turn to unwind before its task is cancelled outright.
STOP_GRACE_S = 10.0


def interrupted_message(reason: str) -> str:
    """The terminal row of a turn stopped from outside, naming what stopped it."""
    return f"Turn interrupted: {reason}. The partial answer is kept."


def not_answered_message(reason: str) -> str:
    """The terminal row of a message that waited for a turn that was stopped from outside."""
    return f"Not answered: {reason} before Claude read this message. Send it again."


@dataclass
class QueuedMessage:
    """A message a person sent while their conversation's turn was running.

    ``frame`` is the message as it came, carrying the id it will run under, so a
    turn that finally runs it writes its rows under the id the person's echo
    already has. ``ws`` is the sender's socket: their frames go there. ``writer``
    is the sender: rows about the message are written as them, and only they may
    add to the conversation it waits in.
    """

    frame: UserMessageMessage
    ws: Any  # websockets ServerConnection; Any keeps this module free of the server import
    writer: AuthInfo

    @property
    def prompt_request_id(self) -> str:
        return self.frame.get("prompt_request_id", "")

    @property
    def content(self) -> str:
        return self.frame.get("content", "")

    @property
    def descriptors(self) -> list[dict[str, Any]]:
        return attachment_descriptors(self.frame.get("attachments"))


@dataclass
class ActiveTurn:
    """One live turn, as the registry knows it.

    ``said`` holds the messages said into this turn that the CLI has not started
    reading yet, by ``prompt_request_id``; the turn's persister takes each out at
    the moment the CLI starts it, so what is left when the turn ends was never read.
    """

    conversation_id: str
    session: BridgeSession
    task: asyncio.Task[None]
    detached: bool = False
    said: dict[str, QueuedMessage] = field(default_factory=dict)


class TurnRegistry:
    """Live AI-chat turns, keyed by conversation and by session."""

    def __init__(
        self,
        sessions: SessionRegistry,
        is_parked: Callable[[BridgeSession], bool],
        abandon_parked: Callable[[BridgeSession], None],
        *,
        stop_grace_s: float = STOP_GRACE_S,
    ) -> None:
        self._sessions = sessions
        self._is_parked = is_parked
        self._abandon_parked = abandon_parked
        self._grace = stop_grace_s
        self._by_conversation: dict[str, ActiveTurn] = {}
        self._by_session: dict[str, ActiveTurn] = {}
        # The registry is the only thing that knows a turn is running, so it is
        # also what the session sweep asks before treating a session as idle.
        sessions.set_live_turn_predicate(self.has_live_unparked_turn)

    # --- registration ----------------------------------------------------

    def start(
        self, conversation_id: str, session: BridgeSession, task: asyncio.Task[None],
    ) -> ActiveTurn:
        """Take ownership of a turn that is about to run.

        A turn started on a session whose socket is already gone (a queued message
        running after the page closed) is detached from birth, so its session is
        released when it ends.
        """
        session.turn_stop_reason = ""
        entry = ActiveTurn(conversation_id, session, task, detached=session.socket_closed)
        if conversation_id:
            self._by_conversation[conversation_id] = entry
        self._by_session[session.session_id] = entry
        task.add_done_callback(lambda _task, e=entry: self._on_done(e))
        return entry

    def live_for_conversation(self, conversation_id: str) -> ActiveTurn | None:
        entry = self._by_conversation.get(conversation_id) if conversation_id else None
        return None if entry is not None and entry.task.done() else entry

    def live_turn(self, session: BridgeSession) -> ActiveTurn | None:
        entry = self._by_session.get(session.session_id)
        return None if entry is not None and entry.task.done() else entry

    def has_live_turn(self, session: BridgeSession) -> bool:
        return self.live_turn(session) is not None

    def has_live_unparked_turn(self, session: BridgeSession) -> bool:
        """True while a turn is working. A parked turn is the sweep's business."""
        return self.live_turn(session) is not None and not self._is_parked(session)

    def said_into(self, session: BridgeSession) -> dict[str, QueuedMessage]:
        """What has been said into the session's running turn and not yet read."""
        entry = self.live_turn(session)
        return entry.said if entry is not None else {}

    def detach_session(self, session: BridgeSession) -> bool:
        """The socket is gone. Say whether its turn keeps the session alive."""
        entry = self.live_turn(session)
        if entry is None:
            return False
        entry.detached = True
        session.socket_closed = True
        return True

    # --- stopping --------------------------------------------------------

    async def stop_all(self, reason: str) -> None:
        for entry in list(self._by_session.values()):
            await self._stop(entry, reason)

    async def _stop(self, entry: ActiveTurn, reason: str) -> None:
        session = entry.session
        session.turn_stop_reason = reason
        self._abandon_parked(session)
        if session.runner is not None:
            # A turn parked on a question is waiting on a future nobody will
            # resolve once the socket is gone — unblock it before interrupting.
            session.runner.resolve_pending_questions("")
            with contextlib.suppress(Exception):
                await session.runner.cancel()
        with contextlib.suppress(asyncio.CancelledError, TimeoutError, Exception):
            await asyncio.wait_for(entry.task, timeout=self._grace)

    # --- completion ------------------------------------------------------

    def _on_done(self, entry: ActiveTurn) -> None:
        self._forget(entry)
        session = entry.session
        if self.live_turn(session) is not None:
            return  # a message that waited for this turn already runs on the session
        self._abandon_parked(session)
        if entry.detached and self._sessions.get(session.session_id) is session:
            with contextlib.suppress(RuntimeError):  # loop already closing
                asyncio.ensure_future(self._sessions.unregister(session.session_id))

    def _forget(self, entry: ActiveTurn) -> None:
        if self._by_conversation.get(entry.conversation_id) is entry:
            self._by_conversation.pop(entry.conversation_id, None)
        if self._by_session.get(entry.session.session_id) is entry:
            self._by_session.pop(entry.session.session_id, None)
