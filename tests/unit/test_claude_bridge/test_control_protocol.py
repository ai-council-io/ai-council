"""Tests for ControlProtocolSession — the Mode 5 bidirectional control-protocol
driver, exercised against in-memory streams (no real claude subprocess)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from claude_bridge.claude_code_runner import parse_stream_line
from claude_bridge.control_protocol import ControlProtocolSession


class FakeReader:
    """asyncio.StreamReader-shaped fake fed via an async queue. Push lines
    (as str) then ``None`` for EOF."""

    def __init__(self) -> None:
        self._q: asyncio.Queue[bytes | None] = asyncio.Queue()

    def feed(self, obj: dict[str, Any] | str) -> None:
        line = obj if isinstance(obj, str) else json.dumps(obj)
        self._q.put_nowait((line + "\n").encode("utf-8"))

    def feed_eof(self) -> None:
        self._q.put_nowait(None)

    async def readline(self) -> bytes:
        item = await self._q.get()
        return b"" if item is None else item


class FakeWriter:
    """Captures written frames as parsed JSON dicts."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        for line in data.decode("utf-8").splitlines():
            if line.strip():
                self.frames.append(json.loads(line))

    async def drain(self) -> None:
        return None


def _passthrough_parse(line: str) -> list[Any] | None:
    """Fake parse_line: yield the decoded object as a single 'event' if it has
    a recognised stream type, else None (mirrors parse_stream_line's contract).
    Returns ``list[Any]`` so the plain test dicts satisfy the ParseLine type."""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    # tool_start / tool_result are included because the REAL parse_stream_line
    # emits them (with ``tool_use_id``) and the idle watchdog now keys on them —
    # a double that swallowed them would hide the very behaviour under test.
    if isinstance(obj, dict) and obj.get("type") in {
        "assistant", "user", "result", "text_delta", "tool_start", "tool_result",
    }:
        return [obj]
    return None


async def _collect(session: ControlProtocolSession, sink: list[Any]) -> None:
    async for ev in session.events():
        sink.append(ev)


@pytest.mark.asyncio
async def test_initialize_and_user_message_frames() -> None:
    w = FakeWriter()
    session = ControlProtocolSession(
        reader=FakeReader(), writer=w,
        on_can_use_tool=lambda t, i: _allow(i), parse_line=_passthrough_parse,
    )
    await session.send_initialize()
    await session.send_user_message("hello")
    assert w.frames[0]["type"] == "control_request"
    assert w.frames[0]["request"]["subtype"] == "initialize"
    assert w.frames[1] == {"type": "user", "message": {"role": "user", "content": "hello"}}


async def _allow(inp: dict[str, Any]) -> dict[str, Any]:
    return {"behavior": "allow", "updatedInput": inp}


@pytest.mark.asyncio
async def test_yields_stream_events_and_skips_control() -> None:
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    sink: list[Any] = []
    task = asyncio.create_task(_collect(session, sink))
    r.feed({"type": "assistant", "message": {"content": []}})
    r.feed({"type": "result", "subtype": "success"})
    r.feed_eof()
    await asyncio.wait_for(task, timeout=2.0)
    assert [e["type"] for e in sink] == ["assistant", "result"]


async def _allow_tool(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
    return {"behavior": "allow", "updatedInput": inp}


@pytest.mark.asyncio
async def test_can_use_tool_answered_with_control_response() -> None:
    r, w = FakeReader(), FakeWriter()

    async def answerer(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
        # Simulate AskUserQuestion: inject answers.
        ui = dict(inp)
        ui["answers"] = {"Pick a color": "Red"}
        return {"behavior": "allow", "updatedInput": ui}

    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=answerer, parse_line=_passthrough_parse,
    )
    sink: list[Any] = []
    task = asyncio.create_task(_collect(session, sink))
    r.feed({
        "type": "control_request", "request_id": "perm_1",
        "request": {"subtype": "can_use_tool", "tool_name": "AskUserQuestion",
                    "input": {"questions": [{"question": "Pick a color"}]}},
    })
    await asyncio.sleep(0.02)  # let the handler run
    r.feed_eof()
    await asyncio.wait_for(task, timeout=2.0)
    # The control_request was NOT yielded as an event.
    assert sink == []
    resp = next(f for f in w.frames if f.get("type") == "control_response")
    assert resp["response"]["request_id"] == "perm_1"
    assert resp["response"]["response"]["behavior"] == "allow"
    assert resp["response"]["response"]["updatedInput"]["answers"] == {"Pick a color": "Red"}


@pytest.mark.asyncio
async def test_pending_decisions_tracks_in_flight_human_wait() -> None:
    r, w = FakeReader(), FakeWriter()
    gate = asyncio.Event()

    async def blocking(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
        await gate.wait()  # simulate waiting on a human
        return {"behavior": "allow"}

    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=blocking, parse_line=_passthrough_parse,
    )
    task = asyncio.create_task(_collect(session, []))
    r.feed({"type": "control_request", "request_id": "p1",
            "request": {"subtype": "can_use_tool", "tool_name": "ExitPlanMode", "input": {}}})
    await asyncio.sleep(0.02)
    assert session.pending_decisions == 1  # paused on the human
    gate.set()
    await asyncio.sleep(0.02)
    assert session.pending_decisions == 0
    r.feed_eof()
    await asyncio.wait_for(task, timeout=2.0)
    assert any(f.get("type") == "control_response" for f in w.frames)


@pytest.mark.asyncio
async def test_callback_exception_is_fail_closed_deny() -> None:
    r, w = FakeReader(), FakeWriter()

    async def boom(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("policy crashed")

    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=boom, parse_line=_passthrough_parse,
    )
    task = asyncio.create_task(_collect(session, []))
    r.feed({"type": "control_request", "request_id": "p1",
            "request": {"subtype": "can_use_tool", "tool_name": "Write", "input": {}}})
    await asyncio.sleep(0.02)
    r.feed_eof()
    await asyncio.wait_for(task, timeout=2.0)
    resp = next(f for f in w.frames if f.get("type") == "control_response")
    assert resp["response"]["response"]["behavior"] == "deny"


@pytest.mark.asyncio
async def test_set_permission_mode_and_interrupt_frames() -> None:
    w = FakeWriter()
    session = ControlProtocolSession(
        reader=FakeReader(), writer=w,
        on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    await session.set_permission_mode("plan")
    await session.interrupt()
    assert w.frames[0]["request"] == {"subtype": "set_permission_mode", "mode": "plan"}
    assert w.frames[1]["request"] == {"subtype": "interrupt"}


@pytest.mark.asyncio
async def test_multi_turn_same_session() -> None:
    # A persistent session: events() is driven once PER TURN. After turn 1's
    # result it returns; the same session can run turn 2 (send_user_message +
    # events() again) without respawning.
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    await session.send_initialize()
    # Turn 1
    await session.send_user_message("turn 1")
    r.feed({"type": "assistant", "message": {"content": []}})
    r.feed({"type": "result", "subtype": "success"})
    t1: list[Any] = []
    await asyncio.wait_for(_collect(session, t1), timeout=2.0)
    assert [e["type"] for e in t1] == ["assistant", "result"]
    # Turn 2 — SAME session, no respawn
    await session.send_user_message("turn 2")
    r.feed({"type": "assistant", "message": {"content": []}})
    r.feed({"type": "result", "subtype": "success"})
    t2: list[Any] = []
    await asyncio.wait_for(_collect(session, t2), timeout=2.0)
    assert [e["type"] for e in t2] == ["assistant", "result"]
    # initialize sent exactly once (turn 2 did not re-handshake).
    inits = [f for f in w.frames if f.get("request", {}).get("subtype") == "initialize"]
    assert len(inits) == 1


@pytest.mark.asyncio
async def test_breaks_after_result_without_eof() -> None:
    # claude with --input-format stream-json stays alive after `result` (it waits
    # for the next user message), so events() must STOP at `result` rather than
    # block waiting for an EOF that never comes. No feed_eof() here — if the loop
    # waited for EOF this would hang and the wait_for would time out.
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    sink: list[Any] = []
    r.feed({"type": "assistant", "message": {"content": []}})
    r.feed({"type": "result", "subtype": "success"})
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert [e["type"] for e in sink] == ["assistant", "result"]


@pytest.mark.asyncio
async def test_idle_timeout_fires_when_silent() -> None:
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1,
    )
    sink: list[Any] = []
    # Never feed a line → the watchdog should trip and yield a stdout_timeout.
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert len(sink) == 1
    assert sink[0]["code"] == "stdout_timeout"


@pytest.mark.asyncio
async def test_idle_timeout_stands_down_while_awaiting_human() -> None:
    # A human answering a question keeps the subprocess silent past the idle
    # timeout — the watchdog MUST NOT kill it while pending_decisions > 0.
    r, w = FakeReader(), FakeWriter()
    gate = asyncio.Event()

    async def blocking(tool: str, inp: dict[str, Any]) -> dict[str, Any]:
        await gate.wait()
        return {"behavior": "allow"}

    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=blocking,
        parse_line=_passthrough_parse, idle_timeout=0.1,
    )
    sink: list[Any] = []
    task = asyncio.create_task(_collect(session, sink))
    r.feed({"type": "control_request", "request_id": "p1",
            "request": {"subtype": "can_use_tool", "tool_name": "AskUserQuestion", "input": {}}})
    # Wait well past idle_timeout while the human "thinks".
    await asyncio.sleep(0.3)
    assert sink == []  # NO stdout_timeout fired
    assert session.pending_decisions == 1
    gate.set()  # human answers
    await asyncio.sleep(0.02)
    r.feed_eof()
    await asyncio.wait_for(task, timeout=2.0)
    assert all(e.get("code") != "stdout_timeout" for e in sink)


@pytest.mark.asyncio
async def test_unknown_control_subtype_acked_empty() -> None:
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    task = asyncio.create_task(_collect(session, []))
    r.feed({"type": "control_request", "request_id": "mcp_1",
            "request": {"subtype": "mcp_message", "server_name": "x"}})
    await asyncio.sleep(0.02)
    r.feed_eof()
    await asyncio.wait_for(task, timeout=2.0)
    resp = next(f for f in w.frames if f.get("type") == "control_response")
    assert resp["response"]["request_id"] == "mcp_1"
    assert resp["response"]["response"] == {}


@pytest.mark.asyncio
async def test_resultless_before_content_is_deferred_then_answer_read() -> None:
    """A content-less ``result`` arriving BEFORE any assistant content (a
    ``--resume`` echo or a retry artifact) is NOT trusted as the terminal: it is
    held, more output proves it spurious, and the read continues to the REAL
    answer. Regression: it used to end the turn early, dropping the answer and
    bleeding it into the next turn. Always on — no recovery flag needed."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    r.feed({"type": "result", "subtype": "success", "result": "echo"})   # spurious echo
    r.feed({"type": "text_delta", "text": "4"})                          # the real answer
    r.feed({"type": "result", "subtype": "success", "result": "done"})   # real terminal
    r.feed_eof()
    sink: list[Any] = []
    async for ev in session.events():
        sink.append(ev)
    assert [e.get("type") for e in sink] == ["text_delta", "result"], sink
    assert any(e.get("type") == "text_delta" and e.get("text") == "4" for e in sink)


@pytest.mark.asyncio
async def test_multiple_spurious_results_then_answer() -> None:
    """Two content-less results (e.g. echo + a retry artifact) before the answer
    are both dropped and the answer is still read (bounded skip)."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    r.feed({"type": "result", "subtype": "success", "result": "echo1"})
    r.feed({"type": "result", "subtype": "success", "result": "echo2"})
    r.feed({"type": "text_delta", "text": "4"})
    r.feed({"type": "result", "subtype": "success", "result": "done"})
    r.feed_eof()
    sink: list[Any] = []
    async for ev in session.events():
        sink.append(ev)
    assert [e.get("type") for e in sink] == ["text_delta", "result"], sink


@pytest.mark.asyncio
async def test_content_then_result_breaks_immediately_no_leak() -> None:
    """Normal turn (content, then result) is unaffected: the result terminates
    immediately, so a later line (the next turn) never leaks into this one."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    r.feed({"type": "text_delta", "text": "hi"})
    r.feed({"type": "result", "subtype": "success", "result": "done"})
    r.feed({"type": "text_delta", "text": "NEXT-TURN"})  # must NOT be read
    r.feed_eof()
    sink: list[Any] = []
    async for ev in session.events():
        sink.append(ev)
    assert [e.get("type") for e in sink] == ["text_delta", "result"]
    assert all(e.get("text") != "NEXT-TURN" for e in sink)


@pytest.mark.asyncio
async def test_genuinely_empty_turn_yields_held_result_on_eof() -> None:
    """A truly empty turn (content-less result, nothing follows) must still
    terminate: the held result is yielded as the terminal on EOF — no hang, no
    data loss."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool, parse_line=_passthrough_parse,
    )
    r.feed({"type": "result", "subtype": "success", "result": "empty"})
    r.feed_eof()
    sink: list[Any] = []
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert [e.get("type") for e in sink] == ["result"]


@pytest.mark.asyncio
async def test_genuinely_empty_turn_yields_held_result_on_idle() -> None:
    """Same, but with no EOF: the idle window elapses and the held content-less
    result is yielded as the terminal (so an idle-disabled config can't hang)."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1,
    )
    r.feed({"type": "result", "subtype": "success", "result": "empty"})
    sink: list[Any] = []
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert [e.get("type") for e in sink] == ["result"]


# --- silence while a TOOL runs is work, not a hang -------------------------- #
# The idle window was sized for "LLM round trips, MCP queries"; a workspace worker
# is asked to build container images and run full suites. Live 2026-07-27: a turn
# was killed at 300 s mid `docker build` — while obeying the project's own
# verify-through-containers rule. Note a probe ("are you OK?") cannot separate the
# two states: a CLI executing a Bash tool is not reading its stdin, so the healthy
# build is exactly the case that would fail to answer.


@pytest.mark.asyncio
async def test_watchdog_stands_down_while_a_tool_is_running() -> None:
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1, tool_idle_timeout=10,
    )
    sink: list[Any] = []
    task = asyncio.create_task(_collect(session, sink))
    r.feed({"type": "tool_start", "tool_use_id": "t1", "tool": "Bash"})
    await asyncio.sleep(0.4)  # 4x the idle window, mid-"build"
    assert all(e.get("code") != "stdout_timeout" for e in sink)
    assert session.tools_in_flight == 1
    r.feed({"type": "tool_result", "tool_use_id": "t1"})
    r.feed({"type": "result", "subtype": "success"})
    await asyncio.wait_for(task, timeout=2.0)
    assert all(e.get("code") != "stdout_timeout" for e in sink)


@pytest.mark.asyncio
async def test_the_idle_watchdog_re_arms_once_the_tool_returns() -> None:
    """Standing down must be temporary — a CLI that goes silent AFTER its tool
    finished is the genuine hang the watchdog was written for."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1, tool_idle_timeout=10,
    )
    sink: list[Any] = []
    r.feed({"type": "tool_start", "tool_use_id": "t1", "tool": "Bash"})
    r.feed({"type": "tool_result", "tool_use_id": "t1"})
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert session.tools_in_flight == 0
    assert sink[-1]["code"] == "stdout_timeout"


@pytest.mark.asyncio
async def test_a_wedged_tool_is_still_bounded() -> None:
    """Generous is not unbounded: a tool that never returns must not hang a turn
    forever, and the message must say WHICH silence expired."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=10, tool_idle_timeout=0.1,
    )
    sink: list[Any] = []
    r.feed({"type": "tool_start", "tool_use_id": "t1", "tool": "Bash"})
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert sink[-1]["code"] == "stdout_timeout"
    assert "a tool has been running" in sink[-1]["message"]
    assert "unresponsive" not in sink[-1]["message"]


@pytest.mark.asyncio
async def test_an_unmatched_result_cannot_re_arm_the_watchdog_under_a_build() -> None:
    """Tracked by id, not counted: a duplicated or orphan result would drive a
    counter negative and re-arm the watchdog underneath a running tool."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1, tool_idle_timeout=10,
    )
    sink: list[Any] = []
    task = asyncio.create_task(_collect(session, sink))
    r.feed({"type": "tool_start", "tool_use_id": "build", "tool": "Bash"})
    r.feed({"type": "tool_result", "tool_use_id": "some-other-tool"})
    r.feed({"type": "tool_result", "tool_use_id": "some-other-tool"})
    await asyncio.sleep(0.4)
    assert session.tools_in_flight == 1          # the build is still in flight
    assert all(e.get("code") != "stdout_timeout" for e in sink)
    r.feed({"type": "tool_result", "tool_use_id": "build"})
    r.feed({"type": "result", "subtype": "success"})
    await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.asyncio
async def test_a_tool_frame_without_an_id_is_not_tracked() -> None:
    """Guessing would be worse than not tracking: a bogus entry never clears and
    would suspend the watchdog for the rest of the turn."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1, tool_idle_timeout=10,
    )
    sink: list[Any] = []
    r.feed({"type": "tool_start", "tool": "Bash"})   # no tool_use_id
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert session.tools_in_flight == 0
    assert sink[-1]["code"] == "stdout_timeout"


@pytest.mark.asyncio
async def test_concurrent_tools_all_have_to_finish() -> None:
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=_passthrough_parse, idle_timeout=0.1, tool_idle_timeout=10,
    )
    sink: list[Any] = []
    task = asyncio.create_task(_collect(session, sink))
    r.feed({"type": "tool_start", "tool_use_id": "a", "tool": "Bash"})
    r.feed({"type": "tool_start", "tool_use_id": "b", "tool": "Bash"})
    r.feed({"type": "tool_result", "tool_use_id": "a"})
    await asyncio.sleep(0.4)
    assert session.tools_in_flight == 1
    assert all(e.get("code") != "stdout_timeout" for e in sink)
    r.feed({"type": "tool_result", "tool_use_id": "b"})
    r.feed({"type": "result", "subtype": "success"})
    await asyncio.wait_for(task, timeout=2.0)


# --- the CLI gave up on the API: its result IS the terminal ------------------ #
# Prod 2026-09-18: the service user's Claude sign-in was dead. The CLI said so in
# half a second — a synthetic ``assistant`` frame flagged ``is_api_error_message``
# followed by an ``is_error`` result — and then sat waiting on stdin for the next
# message, as a stream-json session does. ``events()`` read that result as a
# content-less LEADING one (``--resume`` echo shape: no text_delta, no tool) and
# held it for the whole 300 s idle window. Every chat turn took five minutes to
# report a failure that was known at t=0.5 s.
#
# The stream below is RECORDED from claude 2.1.276 against a throwaway HOME holding
# the exact credentials shape the prod file had (both tokens empty, expiresAt 0).
# Only recorder-environment fields were blanked (the initialize answer's command
# list, cwd, memory/socket paths, slash commands); every frame the bridge reads is
# the CLI's own bytes.

_DEAD_SIGNIN_STREAM = (
    Path(__file__).parent / "fixtures" / "claude_2_1_276_dead_signin.jsonl"
)


def _recorded_dead_signin() -> list[str]:
    return _DEAD_SIGNIN_STREAM.read_text().splitlines()


@pytest.mark.asyncio
async def test_a_turn_the_cli_failed_ends_at_its_result_not_at_the_idle_window() -> None:
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=parse_stream_line, idle_timeout=300,
    )
    for line in _recorded_dead_signin():
        r.feed(line)
    # No EOF: the real CLI keeps its stdin open and waits for the next message.
    sink: list[Any] = []
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    errors = [e for e in sink if e.get("type") == "error"]
    assert [e.get("code") for e in errors] == ["claude_error"], sink
    assert errors[0]["message"] == (
        "Failed to authenticate: OAuth session expired and could not be refreshed"
    )


@pytest.mark.asyncio
async def test_without_the_cli_s_api_error_frame_a_leading_result_is_still_held() -> None:
    """Control: the same recorded result, minus the frame in which the CLI says it
    gave up, keeps the answer-loss guard — the held result is dropped as spurious
    once a real answer follows. The shortcut keys on the CLI's own verdict, not on
    ``is_error`` in general."""
    r, w = FakeReader(), FakeWriter()
    session = ControlProtocolSession(
        reader=r, writer=w, on_can_use_tool=_allow_tool,
        parse_line=parse_stream_line, idle_timeout=300,
    )
    for line in _recorded_dead_signin():
        if json.loads(line).get("type") != "assistant":
            r.feed(line)
    r.feed({
        "type": "stream_event",
        "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "4"}},
    })
    r.feed({"type": "result", "subtype": "success", "is_error": False, "result": "4"})
    r.feed_eof()
    sink: list[Any] = []
    await asyncio.wait_for(_collect(session, sink), timeout=2.0)
    assert [e.get("text") for e in sink if e.get("type") == "text_delta"] == ["4"]
    assert not [e for e in sink if e.get("type") == "error"], sink
