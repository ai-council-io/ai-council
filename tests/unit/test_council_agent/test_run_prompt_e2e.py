"""End-to-end tests for a workspace chat TURN through the REAL bridge stack.

Unlike ``test_run_prompt.py`` (which injects a ``_FakeRunner`` that yields
already-parsed ``ServerMessage``s and therefore BYPASSES the stream-json parser),
these drive the full path:

    raw stream-json bytes
      → ControlProtocolSession.events()   (parse + turn-boundary / defer logic)
      → ClaudeCodeRunner.run_turn          (persistent control-protocol session)
      → run_prompt                         (buffering, serialization, terminal)
      → the streamed PromptEvents          (== what the UI renders / gets persisted)

The ONLY thing mocked is the genuine external boundary: the ``claude`` subprocess
(``asyncio.create_subprocess_exec``). Everything between is the real code.

This is the layer that the ``--resume`` echo answer-loss bug lived in and that no
prior test exercised — so the edge cases (a content-less ``result`` before the
answer, an empty turn, the happy path) are encoded here as deterministic
scenarios. See convention "Write e2e edge-case tests for every substantial
change".
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.agent.v1 import AgentMessage, RunPromptRequest
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.question_router import QuestionRouter
from council_agent.handlers.run_prompt import run_prompt


class _CapturingStdin:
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
    def __init__(self, stdout: asyncio.StreamReader, stdin: _CapturingStdin) -> None:
        self.stdout = stdout
        self.stdin = stdin
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.returncode: int | None = None

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9

    def terminate(self) -> None:
        self.returncode = -15


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


def _text_delta(text: str) -> dict[str, Any]:
    return {"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "text_delta", "text": text},
    }}


def _streamed_text(sender: _Sender) -> str:
    """Concatenate every ``text_delta`` PromptEvent the handler streamed."""
    import betterproto
    out = []
    for m in sender.sent:
        ev = m.prompt_event
        if ev is None:
            continue
        name, payload = betterproto.which_one_of(ev, "payload")
        if name == "text_delta":
            out.append(cast("Any", payload).text)
    return "".join(out)


async def _run_turn_e2e(
    monkeypatch: pytest.MonkeyPatch,
    work_dir: Path,
    stream_lines: list[dict[str, Any]],
    *,
    message: str = "2+2",
) -> tuple[_Sender, Any]:
    """Drive ONE run_prompt turn through the real runner + a mocked claude that
    emits ``stream_lines``. Returns (sender, outcome)."""
    settings = BridgeSettings(
        claude_stdout_idle_timeout_seconds=0,
        claude_token_autorefresh_enabled=False,
    )

    async def _allow(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    runner = ClaudeCodeRunner(
        settings, dev_mode=True,
        question_router=QuestionRouter(), permission_decider=_allow,
    )

    async def _no_oauth(model: str) -> None:
        del model
        return None

    monkeypatch.setattr(runner, "_ensure_oauth_token_fresh", _no_oauth)

    stdout = asyncio.StreamReader()
    for ln in stream_lines:
        stdout.feed_data((json.dumps(ln) + "\n").encode("utf-8"))
    stdout.feed_eof()

    async def _fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
        return _FakeProc(stdout, _CapturingStdin())

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    def _builder(*, provider: str, model: str, settings: Any,  # noqa: ANN401, ARG001
                 log: Any = None, mentor_decide: Any = None) -> tuple[Any, None]:  # noqa: ANN401, ARG001
        return runner, None

    sender = _Sender()
    outcome = await run_prompt(
        RunPromptRequest(
            task_id="task-e2e", message=message, session_id="",
            provider="claude-code", model="", attachments=[], mcp_config_path="",
        ),
        work_dir=work_dir,
        send=sender,
        request_id="req-e2e",
        runner_registry={},
        mentor_holder=None,  # worker-only turn (no mentor) for a clean stack
        settings_factory=lambda: settings,
        runner_builder=_builder,
    )
    return sender, outcome


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    (tmp_path / "task-task-e2e").mkdir()
    return tmp_path


@pytest.mark.asyncio
async def test_e2e_resume_echo_before_answer_does_not_drop_the_answer(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    """THE regression: claude (on a --resume turn) prepends a content-less
    ``result`` echoing the resumed session, THEN streams the real answer. The
    answer must reach the stream — it used to be dropped (turn ended on the echo)
    and bleed into the next turn."""
    sender, outcome = await _run_turn_e2e(monkeypatch, work_dir, [
        {"type": "system", "subtype": "init", "session_id": "s1"},
        {"type": "result", "subtype": "success", "result": "echo"},  # resume echo
        _text_delta("4"),                                            # the real answer
        {"type": "result", "subtype": "success", "result": "done"},  # real terminal
    ])
    assert outcome.error == "", outcome.error
    assert _streamed_text(sender) == "4", "answer lost to the resume echo"


@pytest.mark.asyncio
async def test_e2e_normal_turn_streams_answer(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    """Happy path: content then result — the answer streams, turn terminates."""
    sender, outcome = await _run_turn_e2e(monkeypatch, work_dir, [
        {"type": "system", "subtype": "init", "session_id": "s1"},
        _text_delta("4"),
        {"type": "result", "subtype": "success", "result": "done"},
    ])
    assert outcome.error == ""
    assert _streamed_text(sender) == "4"


@pytest.mark.asyncio
async def test_e2e_empty_turn_terminates_without_hang(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    """A genuinely empty turn (content-less result, nothing after) must still
    terminate (the deferred result is yielded on EOF) — no hang, clean outcome."""
    sender, outcome = await asyncio.wait_for(
        _run_turn_e2e(monkeypatch, work_dir, [
            {"type": "system", "subtype": "init", "session_id": "s1"},
            {"type": "result", "subtype": "success", "result": "empty"},
        ]),
        timeout=5.0,
    )
    assert outcome.error == ""
    assert _streamed_text(sender) == ""  # no answer, but the turn completed


class _Spawn:
    """One ``claude`` process: the lines it prints, then EOF (or silence)."""

    def __init__(
        self, lines: list[dict[str, Any]], *, eof: bool = True, returncode: int = 0,
    ) -> None:
        self.lines = lines
        self.eof = eof
        self.returncode = returncode


class _ExitingProc(_FakeProc):
    def __init__(
        self, stdout: asyncio.StreamReader, stdin: _CapturingStdin, returncode: int,
    ) -> None:
        super().__init__(stdout, stdin)
        self._exit = returncode

    async def wait(self) -> int:
        self.returncode = self._exit
        return self._exit


def _kinds(sender: _Sender) -> list[str]:
    import betterproto
    return [
        betterproto.which_one_of(m.prompt_event, "payload")[0]
        for m in sender.sent if m.prompt_event is not None
    ]


def _terminals(sender: _Sender) -> list[str]:
    return [k for k in _kinds(sender) if k in ("turn_complete", "error")]


async def _run_spawns_e2e(
    monkeypatch: pytest.MonkeyPatch,
    work_dir: Path,
    spawns: list[_Spawn],
    *,
    idle_timeout_s: int = 0,
) -> tuple[_Sender, Any, list[_Spawn]]:
    """Drive one turn through real runners wired as the dispatcher wires them —
    a persistent runner plus a resetter that builds a fresh one — over a
    ``claude`` spawned once per entry of ``spawns``. Returns the spawns actually
    started."""
    settings = BridgeSettings(
        claude_stdout_idle_timeout_seconds=idle_timeout_s,
        claude_token_autorefresh_enabled=False,
    )

    async def _allow(tool: str, inp: dict[str, Any]) -> tuple[bool, str]:
        return True, ""

    async def _no_oauth(model: str) -> None:
        del model

    def _new_runner() -> ClaudeCodeRunner:
        runner = ClaudeCodeRunner(
            settings, dev_mode=True,
            question_router=QuestionRouter(), permission_decider=_allow,
        )
        monkeypatch.setattr(runner, "_ensure_oauth_token_fresh", _no_oauth)
        return runner

    pending: list[_Spawn] = list(spawns)
    started: list[_Spawn] = []

    async def _fake_exec(*_a: Any, **_k: Any) -> _FakeProc:
        spawn = pending.pop(0)
        started.append(spawn)
        stdout = asyncio.StreamReader()
        for ln in spawn.lines:
            stdout.feed_data((json.dumps(ln) + "\n").encode("utf-8"))
        if spawn.eof:
            stdout.feed_eof()
        return _ExitingProc(stdout, _CapturingStdin(), spawn.returncode)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    first = _new_runner()

    async def _resetter(**_kw: Any) -> ClaudeCodeRunner:  # noqa: ANN401
        return _new_runner()

    sender = _Sender()
    outcome = await run_prompt(
        RunPromptRequest(task_id="task-e2e", message="2+2", provider="claude-code"),
        work_dir=work_dir,
        send=sender,
        request_id="req-e2e",
        runner_registry={},
        settings_factory=lambda: settings,
        runner_provider=lambda **_kw: first,
        runner_resetter=_resetter,
    )
    return sender, outcome, started


_INIT = {"type": "system", "subtype": "init", "session_id": "s1"}
_UNAUTHORIZED = {
    "type": "result", "subtype": "success", "is_error": True,
    "result": "API Error: 401 authentication_error",
}


@pytest.mark.asyncio
async def test_e2e_a_401_before_any_output_is_retried_on_a_fresh_process(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    """The OAuth refresh race: the first inference 401s, the next one works. The
    person sees only the attempt that worked."""
    sender, outcome, started = await asyncio.wait_for(_run_spawns_e2e(
        monkeypatch, work_dir, [
            _Spawn([
                _INIT,
                {"type": "system", "subtype": "api_retry", "error_status": 401,
                 "attempt": 1, "max_retries": 3},
                _UNAUTHORIZED,
            ]),
            _Spawn([_INIT, _text_delta("4"),
                    {"type": "result", "subtype": "success", "result": "done"}]),
        ],
    ), timeout=10.0)

    assert len(started) == 2
    assert outcome.error == ""
    assert _streamed_text(sender) == "4"
    assert "warning" not in _kinds(sender), "the doomed attempt stays out of sight"
    assert _terminals(sender) == ["turn_complete"]


@pytest.mark.asyncio
async def test_e2e_a_401_after_output_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    """Retrying here would show the person the same words twice."""
    sender, outcome, started = await asyncio.wait_for(_run_spawns_e2e(
        monkeypatch, work_dir, [
            _Spawn([_INIT, _text_delta("half"), _UNAUTHORIZED]),
            _Spawn([_INIT, _text_delta("never")]),
        ],
    ), timeout=10.0)

    assert len(started) == 1
    assert outcome.error == ""
    assert _streamed_text(sender) == "half"
    assert _terminals(sender) == ["error"]


@pytest.mark.asyncio
async def test_e2e_a_turn_of_tool_calls_only_ends_once(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    sender, outcome, _ = await asyncio.wait_for(_run_spawns_e2e(
        monkeypatch, work_dir, [_Spawn([
            _INIT,
            {"type": "assistant", "session_id": "s1", "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "Read",
                             "input": {"file_path": "a.py"}}],
            }},
            {"type": "user", "session_id": "s1", "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1",
                             "content": "x = 1"}],
            }},
            {"type": "result", "subtype": "success", "result": ""},
        ])],
    ), timeout=10.0)

    assert outcome.error == ""
    kinds = _kinds(sender)
    assert "tool_start" in kinds
    assert "tool_result" in kinds
    assert _streamed_text(sender) == ""
    assert _terminals(sender) == ["turn_complete"]
    assert kinds[-1] == "turn_complete"


@pytest.mark.asyncio
async def test_e2e_a_process_that_dies_mid_turn_still_ends_the_turn_once(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    sender, _, started = await asyncio.wait_for(_run_spawns_e2e(
        monkeypatch, work_dir, [
            _Spawn([_INIT, _text_delta("partial")], returncode=1),
        ],
    ), timeout=10.0)

    assert len(started) == 1
    assert _streamed_text(sender) == "partial"
    assert len(_terminals(sender)) == 1


@pytest.mark.asyncio
async def test_e2e_a_silent_process_is_stopped_by_the_idle_watchdog(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path,
) -> None:
    sender, _, _ = await asyncio.wait_for(_run_spawns_e2e(
        monkeypatch, work_dir, [_Spawn([_INIT, _text_delta("thinking")], eof=False)],
        idle_timeout_s=1,
    ), timeout=15.0)

    assert _streamed_text(sender) == "thinking"
    assert _terminals(sender) == ["error"]
