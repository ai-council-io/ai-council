"""``delivered_live`` must mean the worker will actually read it.

The interjection window is "there is a turn to speak into". Observed on the first live probe,
2026-08-05: a message written 320 ms before ``turn completed`` was reported ``delivered_live=True``
and reached nobody (knowledge/note/d1fd50da6ef24a2e9e5c7be9d8047ab1).

The window belongs to the control-protocol session (``live_turn_input``): it opens with the turn's
first message and closes in the very read that decides the turn is over — pinned against the CLI's
recorded streams in ``test_a_message_said_into_a_running_turn.py``. This file holds the runner's
side: ``interject`` hands the words to that session and to nothing else, and says "not live"
whenever there is no live process to hand them to.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from claude_bridge.claude_code_runner import ClaudeCodeRunner, parse_stream_line
from claude_bridge.control_protocol import ControlProtocolSession


class _Session:
    """The session's side as the runner sees it: ``speak`` answers for the window."""

    def __init__(self, *, accepting: bool = True) -> None:
        self.said: list[tuple[str, str]] = []
        self.accepting = accepting

    async def speak(self, content: str, message_id: str = "") -> bool:
        if not self.accepting:
            return False
        self.said.append((content, message_id))
        return True


class _Process:
    returncode: int | None = None


def _runner_mid_turn(session: Any) -> ClaudeCodeRunner:  # noqa: ANN401 — a fake of the session
    """A runner with a live control-protocol process, built without a subprocess."""
    runner = ClaudeCodeRunner.__new__(ClaudeCodeRunner)
    runner._cp_session = session  # noqa: SLF001
    runner._cp_process = _Process()  # type: ignore[assignment]  # noqa: SLF001
    return runner


@pytest.mark.asyncio
class TestTheRunnerHandsTheWordsToTheSession:
    async def test_the_words_and_their_id_reach_the_session(self) -> None:
        session = _Session()
        runner = _runner_mid_turn(session)

        assert await runner.interject("use the existing script", "m-1") is True
        assert session.said == [("use the existing script", "m-1")]

    async def test_a_closed_window_is_not_live(self) -> None:
        session = _Session(accepting=False)
        runner = _runner_mid_turn(session)

        assert await runner.interject("too late") is False
        assert session.said == []

    async def test_no_session_is_not_live(self) -> None:
        runner = _runner_mid_turn(None)

        assert await runner.interject("hello") is False

    async def test_a_dead_process_is_not_live(self) -> None:
        session = _Session()
        runner = _runner_mid_turn(session)
        runner._cp_process.returncode = 0  # type: ignore[union-attr]  # noqa: SLF001

        assert await runner.interject("hello") is False
        assert session.said == []


class _Reader:
    async def readline(self) -> bytes:
        await asyncio.sleep(3600)
        return b""


class _Writer:
    def __init__(self, *, broken: bool = False) -> None:
        self.frames: list[dict[str, Any]] = []
        self._broken = broken

    def write(self, data: bytes) -> None:
        if self._broken:
            msg = "stdin closed"
            raise RuntimeError(msg)
        self.frames.extend(json.loads(x) for x in data.decode().splitlines() if x.strip())

    async def drain(self) -> None:
        return None


async def _allow(_tool: str, inp: dict[str, Any]) -> dict[str, Any]:
    return {"behavior": "allow", "updatedInput": inp}


def _open_session(writer: _Writer) -> ControlProtocolSession:
    session = ControlProtocolSession(
        reader=_Reader(), writer=writer, on_can_use_tool=_allow, parse_line=parse_stream_line,
    )
    session.turn_input.open()
    return session


@pytest.mark.asyncio
class TestTheSessionSaysWhatItDid:
    async def test_it_is_a_message_not_an_interrupt(self) -> None:
        """The human is redirecting the worker, not stopping it — an interrupt would throw away
        the very turn they are steering."""
        writer = _Writer()
        session = _open_session(writer)

        assert await session.speak("try the other approach") is True
        assert writer.frames == [
            {"type": "user", "message": {"role": "user", "content": "try the other approach"}},
        ]

    @pytest.mark.parametrize("blank", ["", "   ", "\n\t"])
    async def test_an_empty_message_is_never_delivered(self, blank: str) -> None:
        writer = _Writer()
        session = _open_session(writer)

        assert await session.speak(blank) is False
        assert writer.frames == []

    async def test_a_failed_write_is_not_a_delivery(self) -> None:
        """Reporting success on a failed write is the one outcome that loses what the human
        said: the caller stops holding it."""
        session = _open_session(_Writer(broken=True))
        session.turn_input.capabilities = frozenset({"msg_lifecycle_v1"})

        assert await session.speak("careful", "m-1") is False
        terminal: Any = {"type": "turn_complete", "usage": {"models": [], "reported": True}}
        assert session.turn_input.settle([terminal]) == [terminal], (
            "a message the CLI never got must not keep the turn open waiting for it"
        )
