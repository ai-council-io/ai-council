"""A message a person says into a running chat turn, against the CLI's own recorded streams.

The streams were recorded from claude 2.1.322 in Mode 5 (`fixtures/claude_2_1_322_*.jsonl`): a
second user message carrying our `uuid` was written to stdin while the first was being answered.
The CLI reports what it did with it in `command_lifecycle` frames (`queued` → `started` →
`completed`), and that report — not a count, not a timer — decides where the turn ends:

* taken at a tool boundary: one `result` answers both, and the turn ends there;
* taken after the answer: the CLI finishes the first answer (`result` #1), then answers the message
  as a second query in the same process (`result` #2) — the turn ends at #2 and its tokens are the
  sum of both segments;
* an interrupt: the turn ends at the interrupted `result`; what the CLI does next with the queued
  message is not read, so the bridge can run it as its own turn.

Only the subprocess is replaced (an in-memory reader fed the recorded lines); the parser is the real
`parse_stream_line`.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from claude_bridge.claude_code_runner import parse_stream_line
from claude_bridge.control_protocol import ControlProtocolSession

B_ID = "11111111-1111-4111-8111-111111111111"
C_ID = "22222222-2222-4222-8222-222222222222"
_FIXTURES = Path(__file__).parent / "fixtures"


def _recorded(name: str) -> list[str]:
    return (_FIXTURES / f"claude_2_1_322_{name}.jsonl").read_text().splitlines()


def _without_lifecycle_capability(lines: list[str]) -> list[str]:
    """The same stream from a CLI that does not declare `msg_lifecycle_v1`."""
    out = []
    for line in lines:
        obj = json.loads(line)
        if obj.get("type") == "system" and obj.get("subtype") == "init":
            obj["capabilities"] = [c for c in obj.get("capabilities", []) if c != "msg_lifecycle_v1"]
        out.append(json.dumps(obj))
    return out


def _first(lines: list[str], frame_type: str) -> int:
    return next(i for i, line in enumerate(lines) if json.loads(line).get("type") == frame_type)


class _Reader:
    """Hands the session one recorded line per read and counts how many it took."""

    def __init__(self) -> None:
        self._q: asyncio.Queue[bytes] = asyncio.Queue()
        self.taken = 0

    def feed(self, line: str) -> None:
        self._q.put_nowait((line + "\n").encode("utf-8"))

    async def readline(self) -> bytes:
        line = await self._q.get()
        self.taken += 1
        return line


class _Writer:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        self.frames.extend(json.loads(x) for x in data.decode("utf-8").splitlines() if x.strip())

    async def drain(self) -> None:
        return None


async def _allow(_tool: str, inp: dict[str, Any]) -> dict[str, Any]:
    return {"behavior": "allow", "updatedInput": inp}


def _session() -> tuple[ControlProtocolSession, _Reader, _Writer]:
    reader, writer = _Reader(), _Writer()
    session = ControlProtocolSession(
        reader=reader, writer=writer, on_can_use_tool=_allow,
        parse_line=parse_stream_line, idle_timeout=30,
    )
    return session, reader, writer


Step = Callable[[], Awaitable[Any]]


async def _drive(
    session: ControlProtocolSession,
    reader: _Reader,
    lines: list[str],
    before: dict[int, Step],
    on_terminal: Step | None = None,
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Feed the recorded lines one at a time, running `before[i]` just before line i.

    Returns what the session yielded and what `on_terminal` answered when the terminal reached the
    consumer — the moment a caller, holding the turn's last frame, could still try to speak.
    """
    sink: list[dict[str, Any]] = []
    answers: list[Any] = []

    async def consume() -> None:
        async for ev in session.events():
            sink.append(dict(ev))
            if on_terminal is not None and ev.get("type") in ("turn_complete", "error"):
                answers.append(await on_terminal())

    task = asyncio.create_task(consume())
    for i, line in enumerate(lines):
        if task.done():
            break
        if i in before:
            await before[i]()
        reader.feed(line)
        for _ in range(10):
            await asyncio.sleep(0)
    await asyncio.wait_for(task, timeout=2.0)
    return sink, answers


def _terminals(sink: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in sink if e.get("type") in ("turn_complete", "error")]


def _started(sink: list[dict[str, Any]]) -> list[str]:
    return [
        e.get("command_uuid", "") for e in sink
        if e.get("type") == "command_lifecycle" and e.get("state") == "started"
    ]


def _output_tokens(event: dict[str, Any]) -> int:
    return sum(m["output_tokens"] for m in event["usage"]["models"])


def _recorded_output_tokens(lines: list[str]) -> list[int]:
    """Each recorded `result`'s own output tokens, as the CLI reported its segment."""
    out = []
    for line in lines:
        obj = json.loads(line)
        if obj.get("type") == "result":
            segment = obj.get("model_usage_since_last_result") or {}
            out.append(sum(int(m.get("outputTokens") or 0) for m in segment.values()))
    return out


@pytest.mark.asyncio
async def test_a_message_taken_at_a_tool_boundary_is_answered_in_the_same_turn() -> None:
    lines = _recorded("message_taken_mid_tool")
    session, reader, writer = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")
    spoken: list[bool] = []

    async def speak() -> None:
        spoken.append(await session.speak("Also: end with BRAVO.", B_ID))

    sink, _ = await _drive(session, reader, lines, {_first(lines, "command_lifecycle"): speak})
    assert spoken == [True]
    assert writer.frames[-1].get("uuid") == B_ID, "the message must carry its id to the CLI"
    assert _started(sink) == [B_ID]
    assert len(_terminals(sink)) == 1
    assert reader.taken == _first(lines, "result") + 1, "the turn ends at the one result"


@pytest.mark.asyncio
async def test_a_message_taken_after_the_answer_keeps_the_turn_open_for_its_answer() -> None:
    lines = _recorded("message_taken_after_the_answer")
    session, reader, _ = _session()
    await session.open_turn("Write a 300-word essay about lighthouses")

    async def speak() -> None:
        assert await session.speak("Also: end with BRAVO.", B_ID)

    sink, _ = await _drive(session, reader, lines, {_first(lines, "command_lifecycle"): speak})
    terminals = _terminals(sink)
    assert [t["type"] for t in terminals] == ["turn_complete"], "one terminal, not one per result"
    first, second = _recorded_output_tokens(lines)
    assert first and second
    assert _output_tokens(terminals[0]) == first + second, "the held result's tokens are not lost"
    assert _started(sink) == [B_ID]
    results = [i for i, line in enumerate(lines) if json.loads(line).get("type") == "result"]
    assert reader.taken == results[1] + 1, "the turn ends at the result that answers the message"


@pytest.mark.asyncio
async def test_two_messages_taken_together_end_the_turn_once() -> None:
    lines = _recorded("two_messages_taken_mid_tool")
    session, reader, _ = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")

    async def speak() -> None:
        assert await session.speak("Also: end with BRAVO.", B_ID)
        assert await session.speak("And add CHARLIE.", C_ID)

    sink, _ = await _drive(session, reader, lines, {_first(lines, "command_lifecycle"): speak})
    assert _started(sink) == [B_ID, C_ID]
    assert len(_terminals(sink)) == 1


@pytest.mark.asyncio
async def test_a_stopped_turn_ends_at_the_interrupted_result_and_leaves_the_message_unread() -> None:
    lines = _recorded("interrupt_with_a_message_queued")
    session, reader, _ = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")
    queued = _first(lines, "command_lifecycle")

    async def speak() -> None:
        assert await session.speak("Also: end with BRAVO.", B_ID)

    sink, _ = await _drive(
        session, reader, lines, {queued: speak, queued + 1: session.interrupt},
    )
    # The CLI answers our interrupt with an `error_during_execution` result. The person asked for
    # the stop, so the turn ended as asked: a turn end, not a failure shown to them as one.
    assert [t["type"] for t in _terminals(sink)] == ["turn_complete"]
    assert _started(sink) == [], "what the CLI does after the stop is not this turn's"
    assert reader.taken == _first(lines, "result") + 1


@pytest.mark.asyncio
async def test_a_stop_while_the_model_streams_ends_as_asked_with_its_tokens_unknown() -> None:
    """Stopped mid-answer, the CLI reports an empty segment for a call that had written text
    (`aborted_streaming`). The turn ends as asked, and says its tokens are unknown, not that it spent none."""
    lines = _recorded("interrupt_while_streaming")
    session, reader, _ = _session()
    await session.open_turn("Without using any tools, write a 900-word essay about lighthouses.")
    asked = next(i for i, line in enumerate(lines) if '"int1"' in line)

    sink, _ = await _drive(session, reader, lines, {asked: session.interrupt})

    terminals = _terminals(sink)
    assert [t["type"] for t in terminals] == ["turn_complete"]
    assert terminals[0]["usage"] == {"models": [], "reported": False}


@pytest.mark.asyncio
async def test_a_stop_before_any_output_ends_at_the_cli_s_answer_without_waiting() -> None:
    """Stopped before the first word (the model still thinking), the CLI's answer is a `result` with no
    content before it — the shape the answer-loss guard holds back as a possible `--resume` echo. Held,
    it waited out the read window; the runner then took the interrupt as ignored, killed the process,
    and the held result surfaced unread as `error_during_execution` (seen live, 2026-11-10). A result
    after our interrupt is the CLI saying the turn is over: it ends the turn, as asked, at once."""
    lines = _recorded("interrupt_before_any_output")
    session, reader, _ = _session()
    await session.open_turn("Without using any tools, write a detailed 3000-word history of the Internet.")
    asked = next(i for i, line in enumerate(lines) if '"int1"' in line)

    sink, _ = await _drive(session, reader, lines, {asked: session.interrupt})

    terminals = _terminals(sink)
    assert [t["type"] for t in terminals] == ["turn_complete"]
    assert terminals[0]["usage"] == {"models": [], "reported": False}
    assert reader.taken == _first(lines, "result") + 1, "the turn ends at the CLI's answer, not after a wait"


@pytest.mark.asyncio
async def test_a_turn_that_fails_on_its_own_still_ends_on_its_error() -> None:
    """The same `error_during_execution` with no stop asked for is the CLI failing: it stays an error."""
    lines = _recorded("interrupt_with_a_message_queued")
    session, reader, _ = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")

    sink, _ = await _drive(session, reader, lines, {})

    assert [t["type"] for t in _terminals(sink)] == ["error"]


@pytest.mark.asyncio
async def test_the_window_closes_in_the_step_that_decides_the_turn_is_over() -> None:
    """The 320 ms defect (knowledge/note/d1fd50da6ef24a2e9e5c7be9d8047ab1): a message written after
    the deciding `result` reaches a CLI nobody reads. Asked while the caller holds the terminal, the
    session must already refuse — before the generator returns."""
    lines = _recorded("message_taken_mid_tool")
    session, reader, _ = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")

    async def speak() -> bool:
        return await session.speak("too late", C_ID)

    _, answers = await _drive(session, reader, lines, {}, on_terminal=speak)
    assert answers == [False]


@pytest.mark.asyncio
async def test_a_cli_that_does_not_report_lifecycle_is_never_handed_an_identified_message() -> None:
    lines = _without_lifecycle_capability(_recorded("message_taken_mid_tool"))
    session, reader, writer = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")
    answers: list[bool] = []

    async def speak() -> None:
        before = len(writer.frames)
        answers.append(await session.speak("Also: end with BRAVO.", B_ID))
        answers.append(len(writer.frames) > before)

    await _drive(session, reader, lines, {_first(lines, "assistant"): speak})
    assert answers == [False, False], "refused, and nothing written"


@pytest.mark.asyncio
async def test_an_unidentified_message_still_goes_into_a_live_turn() -> None:
    """The workspace interjects without an id and keeps its old contract."""
    lines = _without_lifecycle_capability(_recorded("message_taken_mid_tool"))
    session, reader, writer = _session()
    await session.open_turn("Use the Bash tool to run exactly: sleep 8; echo first-done")
    answers: list[bool] = []

    async def speak() -> None:
        answers.append(await session.speak("Also: end with BRAVO."))

    await _drive(session, reader, lines, {_first(lines, "assistant"): speak})
    assert answers == [True]
    assert "uuid" not in writer.frames[-1]


@pytest.mark.asyncio
async def test_nothing_is_said_into_a_turn_that_has_not_opened() -> None:
    session, _, writer = _session()
    assert await session.speak("hello") is False
    assert writer.frames == []
