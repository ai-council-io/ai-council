"""The sessions one chat socket works through: one for each conversation it runs a turn in at once.

A session drives one runner, and a runner one turn. A tab is a single socket for every conversation
of the project, so with one session per socket a message in conversation Y had to stop the turn
running in X (`knowledge/note/ee845a4a434e45e8839502b770714ec2`). The socket now takes a session
that is free — its own first one when it can — and opens another only while every one it holds is
running a turn. Each session keeps its own runner, scratch directory and MCP config, so two answers
of one tab cannot read each other's files.

What it does NOT do: hold more sessions than the person may have (`max_sessions_per_user`). When
every session is busy and none may be added, ``free_session`` answers None and the caller refuses
the message with a reason, leaving the text with the person.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from claude_bridge.session_manager import BridgeSession


class SocketSessions:
    """The sessions of one socket, its first (``primary``) registered at sign-in."""

    def __init__(
        self,
        primary: BridgeSession,
        *,
        busy: Callable[[BridgeSession], bool],
        may_add: Callable[[], bool],
        open_session: Callable[[str], Awaitable[BridgeSession]],
    ) -> None:
        self.primary = primary
        self._sessions = [primary]
        self._busy = busy
        self._may_add = may_add
        self._open = open_session

    def __iter__(self) -> Iterator[BridgeSession]:
        return iter(list(self._sessions))

    def touch(self) -> None:
        """A frame arrived: none of this socket's sessions is idle."""
        for session in self._sessions:
            session.touch()

    async def free_session(self) -> BridgeSession | None:
        """A session of this socket with no turn running, opened if it must be."""
        for session in self._sessions:
            if not self._busy(session):
                return session
        if not self._may_add():
            return None
        session = await self._open(f"{self.primary.session_id}~{len(self._sessions)}")
        self._sessions.append(session)
        return session
