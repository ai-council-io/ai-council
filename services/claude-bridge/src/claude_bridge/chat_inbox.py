"""A message for a conversation whose turn is running: said into that turn, or kept for the next one.

The message is the person's from the moment the bridge acknowledges it, so it is written down first:
a ``queued_message`` row, durable through the outbox. It becomes a ``user_message`` only when the
model takes it — when the CLI starts reading it inside the running turn (``command_lifecycle``,
``live_turn_input``), or when its own turn starts — so the transcript places it where the model read
it, not in the middle of an answer the model was still giving to the message before.

What it does NOT do: survive a bridge that dies without stopping (``kill -9``). The rows are durable;
the turn that would have answered is not, and neither is the queue, so such a message stays a
``queued_message`` with no answer — the same as a turn cut off that way.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from claude_bridge.attachments import save_attachments
from claude_bridge.auth import AuthInfo
from claude_bridge.claude_code_runner import apply_attachment_tags
from claude_bridge.outbox import PersistenceOutbox
from claude_bridge.turn_lifecycle import ActiveTurn, QueuedMessage, TurnRegistry, not_answered_message

if TYPE_CHECKING:
    from claude_bridge.protocol import UserMessageMessage
    from claude_bridge.session_manager import BridgeSession
    from claude_bridge.socket_sessions import SocketSessions

logger = structlog.get_logger(__name__)

#: The kind of the row that holds a message waiting to be read (see module docstring).
QUEUED_KIND = "queued_message"

#: Why a waiting message was closed when its turn ended and no session was left to run it.
ALL_SESSIONS_BUSY = "every chat session this tab may open was busy"

#: Starts a message as its conversation's turn: (the sender's socket, the session, the message).
StartTurn = Callable[[Any, "BridgeSession", "UserMessageMessage"], None]


@dataclass(frozen=True)
class Row:
    """One transcript row, as the outbox takes it."""

    conversation_id: str
    prompt_request_id: str
    role: str
    kind: str
    content: str = ""
    attachments: list[dict[str, Any]] | None = None
    turn_seq: int = 0


async def enqueue_row(outbox: PersistenceOutbox, writer: AuthInfo, row: Row) -> bool:
    """Durably enqueue one transcript row as ``writer``; False only when the local write failed."""
    try:
        await outbox.enqueue(
            conversation_id=row.conversation_id, user_id=writer.user_id,
            company_id=writer.company_id, writer_role=writer.role,
            role=row.role, kind=row.kind, content=row.content,
            attachments=row.attachments or None,
            prompt_request_id=row.prompt_request_id, turn_seq=row.turn_seq,
        )
    except Exception:  # noqa: BLE001 — a failed local write is reported, never raised into a turn
        logger.warning(
            "outbox enqueue (%s) failed conversation=%s", row.kind, row.conversation_id, exc_info=True,
        )
        return False
    return True


async def say_into(turn: ActiveTurn, queued: QueuedMessage, attachments_dir: str) -> bool:
    """Hand the message to the turn's running CLI under its id. True when the turn has it.

    It is registered as said BEFORE the write: the CLI can report that it started reading the
    message before ``interject`` returns, and the turn's persister must already know whose words
    those are. A turn that ends during the write takes back what was said into it (``after_turn``),
    so a message gone from ``said`` by then is that turn's to run, not the caller's to queue again.
    """
    runner = turn.session.runner
    if runner is None:
        return False
    try:
        paths = save_attachments(queued.frame.get("attachments"), attachments_dir)
    except (OSError, ValueError):  # binascii.Error is a ValueError
        logger.warning("attachments of a message said into a turn could not be staged", exc_info=True)
        return False  # it runs as its own turn, which reports the attachment failure to the person
    text = apply_attachment_tags(queued.content, paths or None)
    turn.said[queued.prompt_request_id] = queued
    if await runner.interject(text, queued.prompt_request_id):
        return True
    return turn.said.pop(queued.prompt_request_id, None) is None


class ChatInbox:
    """The messages of conversations whose turn is running, oldest first per conversation.

    A message is said into the running turn when that turn can take it, and otherwise waits; when
    the turn ends, what it never read runs next, in the order it came. One rule keeps every message
    answered exactly once: a waiting message is started only where no turn of its conversation runs,
    decided with no ``await`` between the check and the start.
    """

    def __init__(
        self,
        turns: TurnRegistry,
        outbox: PersistenceOutbox,
        notify: Callable[[], None],
        start_turn: StartTurn,
        attachments_dir: str,
    ) -> None:
        self._turns = turns
        self._outbox = outbox
        self._notify = notify
        self._start = start_turn
        self._attachments_dir = attachments_dir
        self._waiting: dict[str, deque[QueuedMessage]] = {}

    def busy(self, conversation_id: str) -> bool:
        """True while the conversation has a running turn, or messages waiting for one."""
        return self.owner(conversation_id) is not None

    def owner(self, conversation_id: str) -> str | None:
        """Whose running turn or waiting messages hold the conversation; None when nothing does.

        The registry is the bridge's, not a user's: a conversation id is all a frame names, so
        whoever adds to a busy conversation must be the person it is busy for.
        """
        live = self._turns.live_for_conversation(conversation_id)
        if live is not None:
            return live.session.auth.user_id
        waiting = self._waiting.get(conversation_id)
        return waiting[0].writer.user_id if waiting else None

    async def keep(self, conversation_id: str, queued: QueuedMessage) -> bool:
        """Write the message down before anyone is told it was taken; False when it could not be."""
        row = Row(conversation_id, queued.prompt_request_id, "user", QUEUED_KIND, queued.content, queued.descriptors)
        if not await enqueue_row(self._outbox, queued.writer, row):
            return False
        self._notify()
        return True

    async def deliver(self, conversation_id: str, queued: QueuedMessage, sockets: SocketSessions) -> None:
        """Say a kept message into the running turn, or let it wait — and run it if nothing else will."""
        live = self._turns.live_for_conversation(conversation_id)
        if live is not None and await say_into(live, queued, self._attachments_dir):
            return
        self._queue(conversation_id, queued)
        await self._run_waiting(conversation_id, sockets)

    async def after_turn(self, session: BridgeSession, conversation_id: str) -> None:
        """What a finished turn leaves: the messages it never read run next, in the order they came.

        Called by the ending turn itself, while it still counts as running. A turn stopped from
        outside (a shutdown, an expired session) runs nothing more: each waiting message is closed
        with that reason, so the person's words stay in the transcript with an answer saying why.
        """
        turn = self._turns.live_turn(session)
        if turn is None or not conversation_id:
            return
        self._queue(conversation_id, *turn.said.values(), first=True)
        turn.said.clear()
        if session.turn_stop_reason:
            await self._close_waiting(conversation_id, session.turn_stop_reason)
            return
        nxt = self._next(conversation_id)
        if nxt is not None:
            self._start(nxt.ws, session, nxt.frame)

    async def _run_waiting(self, conversation_id: str, sockets: SocketSessions) -> None:
        """Start the oldest waiting message when no turn is left to take it (it ended meanwhile)."""
        if self._turns.live_for_conversation(conversation_id) is not None:
            return  # the running turn takes the queue when it ends
        session = await sockets.free_session()
        # Opening a session awaits: a turn may have started meanwhile, and it takes the queue then.
        if self._turns.live_for_conversation(conversation_id) is not None:
            return
        if session is None:
            await self._close_waiting(conversation_id, ALL_SESSIONS_BUSY)
            return
        nxt = self._next(conversation_id)
        if nxt is not None:
            self._start(nxt.ws, session, nxt.frame)

    async def _close_waiting(self, conversation_id: str, reason: str) -> None:
        """Answer every waiting message with why it was not read — again for any that came meanwhile."""
        while waiting := list(self._waiting.pop(conversation_id, ())):
            for queued in waiting:
                answer = not_answered_message(reason)
                row = Row(conversation_id, queued.prompt_request_id, "system", "error", answer, turn_seq=1)
                await enqueue_row(self._outbox, queued.writer, row)
            self._notify()

    def _queue(self, conversation_id: str, *messages: QueuedMessage, first: bool = False) -> None:
        waiting = self._waiting.setdefault(conversation_id, deque())
        if first:
            waiting.extendleft(reversed(messages))
        else:
            waiting.extend(messages)

    def _next(self, conversation_id: str) -> QueuedMessage | None:
        waiting = self._waiting.get(conversation_id)
        message = waiting.popleft() if waiting else None
        if waiting is not None and not waiting:
            self._waiting.pop(conversation_id, None)
        return message
