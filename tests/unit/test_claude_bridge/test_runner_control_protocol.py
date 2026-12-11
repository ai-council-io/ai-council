"""Integration test for ClaudeCodeRunner._run_turn_control_protocol (Mode 5).

Drives the runner's control-protocol turn against a FAKE claude subprocess
(create_subprocess_exec patched), exercising the full AskUserQuestion round trip:
stdout feeds a can_use_tool → runner emits question_raised → test answers via the
QuestionRouter → runner writes the control_response → final result is yielded.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.question_router import QuestionRouter


class _CapturingStdin:
    """stdin writer that records frames the runner writes (initialize, user
    message, control_responses)."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        for line in data.decode("utf-8").splitlines():
            if line.strip():
                self.frames.append(json.loads(line))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


class _FakeProc:
    def __init__(self, stdout: asyncio.StreamReader, stdin: _CapturingStdin,
                 stderr: asyncio.StreamReader) -> None:
        self.stdout = stdout
        self.stdin = stdin
        self.stderr = stderr
        self.returncode: int | None = None

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9

    def terminate(self) -> None:
        self.returncode = -15


@pytest.mark.asyncio
async def test_control_protocol_askuserquestion_round_trip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any,
) -> None:
    settings = BridgeSettings(
        claude_stdout_idle_timeout_seconds=0,  # disable watchdog for determinism
        claude_token_autorefresh_enabled=False,
    )
    router = QuestionRouter()

    async def allow_decider(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    runner = ClaudeCodeRunner(
        settings, dev_mode=True,
        question_router=router, permission_decider=allow_decider,
    )

    async def _no_oauth(model: str) -> None:
        del model
        return None

    monkeypatch.setattr(runner, "_ensure_oauth_token_fresh", _no_oauth)

    stdout = asyncio.StreamReader()
    stdin = _CapturingStdin()
    stderr = asyncio.StreamReader()
    stderr.feed_eof()

    async def _fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
        return _FakeProc(stdout, stdin, stderr)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    def feed(obj: dict[str, Any]) -> None:
        stdout.feed_data((json.dumps(obj) + "\n").encode("utf-8"))

    events: list[Any] = []

    async def _consume() -> None:
        async for ev in runner.run_turn(
            message="ask me a color", project_path=str(tmp_path),
            session_id=None, mcp_config_path="/tmp/mcp.json",
        ):
            events.append(ev)

    consumer = asyncio.create_task(_consume())
    await asyncio.sleep(0.02)  # let the runner spawn + send handshake

    # Runner should have sent initialize + the user message over stdin.
    assert stdin.frames[0]["request"]["subtype"] == "initialize"
    assert stdin.frames[1] == {"type": "user", "message": {"role": "user", "content": "ask me a color"}}

    # The worker calls AskUserQuestion → control_request over stdout.
    feed({
        "type": "control_request", "request_id": "perm_9",
        "request": {"subtype": "can_use_tool", "tool_name": "AskUserQuestion",
                    "input": {"questions": [{"question": "Pick a color",
                                             "options": [{"label": "Red"}, {"label": "Blue"}]}]}},
    })

    # Wait for the runner to emit question_raised to us (the UI).
    qid = None
    for _ in range(100):
        await asyncio.sleep(0.01)
        q = next((e for e in events if e.get("type") == "question_raised"), None)
        if q is not None:
            qid = q["question_id"]
            payload = json.loads(q["question"])
            assert payload["kind"] == "question"
            break
    assert qid is not None, "runner never emitted question_raised"

    # Human answers via the UI → answer_question → router.
    await runner.answer_question(qid, json.dumps({"answers": {"Pick a color": "Blue"}}))

    # The runner must write a control_response allowing the tool with the answer.
    resp: dict[str, Any] | None = None
    for _ in range(100):
        await asyncio.sleep(0.01)
        resp = next((f for f in stdin.frames if f.get("type") == "control_response"), None)
        if resp is not None:
            break
    assert resp is not None, "runner never wrote the control_response"
    assert resp["response"]["request_id"] == "perm_9"
    assert resp["response"]["response"]["behavior"] == "allow"
    assert resp["response"]["response"]["updatedInput"]["answers"] == {"Pick a color": "Blue"}

    # Worker finishes; close stdout → turn ends. parse_stream_line maps a
    # ``result`` line to a ``turn_complete`` event.
    feed({"type": "result", "subtype": "success", "result": "You picked Blue."})
    stdout.feed_eof()
    await asyncio.wait_for(consumer, timeout=2.0)

    assert any(e.get("type") == "turn_complete" for e in events)


@pytest.mark.asyncio
async def test_persistent_session_two_turns_no_respawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any,
) -> None:
    """Approach A: the control-protocol claude process persists across turns —
    two turns spawn ONE process, send initialize ONCE, no --resume."""
    settings = BridgeSettings(
        claude_stdout_idle_timeout_seconds=0,
        claude_token_autorefresh_enabled=False,
    )

    async def allow(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    runner = ClaudeCodeRunner(
        settings, dev_mode=True,
        question_router=QuestionRouter(), permission_decider=allow,
    )

    async def _no_oauth(model: str) -> None:
        del model
        return None

    monkeypatch.setattr(runner, "_ensure_oauth_token_fresh", _no_oauth)

    stdout = asyncio.StreamReader()
    stdin = _CapturingStdin()
    stderr = asyncio.StreamReader()
    stderr.feed_eof()
    spawn_count = 0

    async def _fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
        nonlocal spawn_count
        spawn_count += 1
        return _FakeProc(stdout, stdin, stderr)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    def feed(obj: dict[str, Any]) -> None:
        stdout.feed_data((json.dumps(obj) + "\n").encode("utf-8"))

    async def _drive(message: str) -> list[Any]:
        out: list[Any] = []
        async for ev in runner.run_turn(
            message=message, project_path=str(tmp_path),
            session_id=None, mcp_config_path="/tmp/mcp.json",
        ):
            out.append(ev)
        return out

    def _text(t: str) -> dict[str, Any]:
        return {"type": "stream_event", "event": {
            "type": "content_block_delta", "delta": {"type": "text_delta", "text": t},
        }}

    # Turn 1 — content then result (events() ends the turn at its terminal result).
    feed(_text("answer one"))
    feed({"type": "result", "subtype": "success", "result": "ok1"})
    t1 = await asyncio.wait_for(_drive("turn one"), timeout=3.0)
    assert any(e.get("type") == "turn_complete" for e in t1)

    # Turn 2 — SAME persistent session (no respawn).
    feed(_text("answer two"))
    feed({"type": "result", "subtype": "success", "result": "ok2"})
    t2 = await asyncio.wait_for(_drive("turn two"), timeout=3.0)
    assert any(e.get("type") == "turn_complete" for e in t2)

    assert spawn_count == 1, "persistent session must NOT respawn per turn"
    inits = [f for f in stdin.frames if f.get("request", {}).get("subtype") == "initialize"]
    assert len(inits) == 1, "initialize handshake sent exactly once"
    users = [f for f in stdin.frames if f.get("type") == "user"]
    assert len(users) == 2, "one user message per turn"
    # No --resume on the control-protocol path (persistent in-process session).
    await runner.close()


@pytest.mark.asyncio
async def test_respawn_after_death_resumes_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any,
) -> None:
    """Resilience: the persistent session captures claude's session id; if the
    process dies, the NEXT turn respawns with ``--resume <id>`` to recover the
    conversation (a brand-new spawn has no --resume)."""
    settings = BridgeSettings(
        claude_stdout_idle_timeout_seconds=0,
        claude_token_autorefresh_enabled=False,
    )

    async def allow(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    runner = ClaudeCodeRunner(
        settings, dev_mode=True,
        question_router=QuestionRouter(), permission_decider=allow,
    )

    async def _no_oauth(model: str) -> None:
        del model
        return None

    monkeypatch.setattr(runner, "_ensure_oauth_token_fresh", _no_oauth)

    cmds: list[list[str]] = []
    procs: list[_FakeProc] = []

    async def _fake_exec(*args: Any, **_k: Any) -> _FakeProc:
        cmds.append([str(a) for a in args])
        stdout = asyncio.StreamReader()
        stderr = asyncio.StreamReader()
        stderr.feed_eof()
        proc = _FakeProc(stdout, _CapturingStdin(), stderr)
        procs.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    async def _drive_with_feed(message: str, lines: list[dict[str, Any]]) -> list[Any]:
        out: list[Any] = []
        before = len(procs)
        task = asyncio.create_task(_collect_run(runner, message, str(tmp_path), out))
        for _ in range(200):  # wait for this turn's process to spawn
            if len(procs) > before:
                break
            await asyncio.sleep(0.005)
        stdout = procs[-1].stdout
        for ln in lines:
            stdout.feed_data((json.dumps(ln) + "\n").encode("utf-8"))
        await asyncio.wait_for(task, timeout=3.0)
        return out

    # Turn 1 — claude announces its session id, answers, then completes.
    await _drive_with_feed("turn one", [
        {"type": "system", "subtype": "init", "session_id": "sess-xyz"},
        {"type": "stream_event", "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "hi"},
        }},
        {"type": "result", "subtype": "success", "result": "ok"},
    ])
    assert runner._cp_session_id == "sess-xyz"  # noqa: SLF001
    assert not any("--resume" in c for c in cmds), "first spawn must be fresh"

    # Process dies.
    procs[0].returncode = 0

    # Turn 2 — respawn must --resume the captured session. On a resume turn
    # claude prepends a content-less ``result`` echoing the resumed session; the
    # driver must SKIP it and read through to the REAL answer. Regression guard:
    # the echo used to end the turn early, losing the answer (no assistant_text)
    # and bleeding it into the next turn.
    out2 = await _drive_with_feed("turn two", [
        {"type": "result", "subtype": "success", "result": "echo"},  # resume echo — skipped
        {"type": "stream_event", "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "real answer"},
        }},
        {"type": "result", "subtype": "success", "result": "ok2"},  # real terminal
    ])
    assert len(procs) == 2, "dead process → respawn"
    assert "--resume" in cmds[1] and "sess-xyz" in cmds[1]
    assert any(
        ev.get("type") == "text_delta" and ev.get("text") == "real answer"
        for ev in out2
    ), f"answer lost to the resume echo after respawn: {out2}"
    await runner.close()


async def _collect_run(
    runner: ClaudeCodeRunner, message: str, project_path: str, out: list[Any],
) -> None:
    async for ev in runner.run_turn(
        message=message, project_path=project_path,
        session_id=None, mcp_config_path="/tmp/mcp.json",
    ):
        out.append(ev)


_DEAD_SIGNIN_STREAM = (
    Path(__file__).parent / "fixtures" / "claude_2_1_276_dead_signin.jsonl"
)


@pytest.mark.asyncio
async def test_a_dead_signin_ends_the_chat_turn_in_seconds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """The AI Chat posture (one-shot control protocol, read-only decider) over the
    stream claude 2.1.276 RECORDED with a dead sign-in, on the production idle
    window (300 s). Only the subprocess is faked; the pre-turn token check, the
    parser and ``events()`` are the real ones, and the credentials file has the
    shape the CLI itself leaves after a refused refresh.

    Prod 2026-09-18 took 300 s per turn here: the CLI reports the failure and then
    keeps stdin open, so nothing but the idle watchdog ended the read."""
    creds = tmp_path / ".credentials.json"
    creds.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "", "refreshToken": "", "expiresAt": 0,
        "scopes": ["user:inference"], "subscriptionType": "team",
    }}))
    settings = BridgeSettings(
        claude_stdout_idle_timeout_seconds=300,
        claude_credentials_path=str(creds),
        mcp_config_root=str(tmp_path / "mcp"),
    )

    async def read_only(_tool: str, _inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    runner = ClaudeCodeRunner(
        settings, question_router=QuestionRouter(), permission_decider=read_only,
    )
    stdout = asyncio.StreamReader()
    stderr = asyncio.StreamReader()
    stderr.feed_eof()
    for line in _DEAD_SIGNIN_STREAM.read_text().splitlines():
        stdout.feed_data((line + "\n").encode("utf-8"))
    # No feed_eof on stdout: the CLI waits for its next message.

    async def _fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
        return _FakeProc(stdout, _CapturingStdin(), stderr)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    events: list[Any] = []
    await asyncio.wait_for(
        _collect_run(runner, "hi", str(tmp_path), events), timeout=3.0,
    )
    errors = [e for e in events if e.get("type") == "error"]
    assert [e.get("code") for e in errors] == ["claude_error"], events
    assert "OAuth session expired and could not be refreshed" in errors[0]["message"]
