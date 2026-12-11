"""``run_prompt`` against a REAL runner and a REAL vendor process.

Every other test of the recovery path replaces the runner with a double. That
is the shape of test that was green on 2026-08-18 while no analysis on the
install could finish, and green again on 2026-08-20 while an answered question
card did nothing at all: both halves of a seam agreeing with a fixture the same
author wrote.

Here the seam is real. ``ClaudeCodeRunner`` spawns
``scripts/internal/fake-claude/claude`` as its vendor binary, talks the actual
control protocol down actual pipes, and the fake CLI records what it was
handed. So the question these tests answer is not "did we intend to splice the
brief in" but "did the brief reach the model's input".

No services, no docker — a subprocess and a pipe. That keeps it in the unit
suite, which is what the release gate runs; an integration test would not gate a
release, and a recovery path nobody gates is one that regresses (this one
already has, twice).
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import AgentMessage, RunPromptRequest
from claude_bridge.config import BridgeSettings
from council_agent.handlers.run_prompt import run_prompt
from council_agent.runner_factory import build_runner_for_workspace

FAKE_CLAUDE = (
    Path(__file__).resolve().parents[3]
    / "scripts" / "internal" / "fake-claude" / "claude"
)


class _Sender:
    """Collects everything the handler puts on the wire."""

    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


def _warning_codes(sender: _Sender) -> list[str]:
    from betterproto import which_one_of

    codes: list[str] = []
    for msg in sender.sent:
        if msg.prompt_event is None:
            continue
        name, payload = which_one_of(msg.prompt_event, "payload")
        if name == "warning" and payload is not None:
            codes.append(payload.code)
    return codes


def _read_transcript(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.fixture
def stand(tmp_path: Path) -> Path:
    (tmp_path / "task-t-real").mkdir()
    return tmp_path


@pytest.fixture
def transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "fake-claude.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_TRANSCRIPT", str(path))
    # One spawn per attempt: the persistent session would otherwise sit waiting
    # for a second user message and the test would hang on process teardown.
    monkeypatch.setenv("FAKE_CLAUDE_ONESHOT", "1")
    return path


def _settings_factory() -> BridgeSettings:
    return BridgeSettings(
        claude_binary=str(FAKE_CLAUDE),
        claude_permission_mode="default",
    )


#: Runners built during a test, so the spawned processes are reaped rather than
#: left for the interpreter to collect after the loop is gone (which surfaces as
#: "Event loop is closed" noise on teardown, and eventually as a flake).
_BUILT: list[Any] = []


def _build_runner(**kwargs: Any) -> tuple[Any, Any]:
    runner, router = build_runner_for_workspace(**kwargs)
    _BUILT.append(runner)
    return runner, router


class _PersistentRunners:
    """The dispatcher's runner lifecycle, in miniature.

    `run_prompt` keeps a runner across turns only when the caller hands it a
    PROVIDER, and rebuilds one on a stale `--resume` only when the caller also
    hands it a RESETTER. `dispatcher.py` supplies both, and it is the only
    production caller — so a test that supplies neither drives the fall-through
    branch nothing ships, which is a different code path with a race of its own:
    the retry re-drives the runner whose subprocess has just exited, and writing
    into that dead stdin raises `ConnectionResetError: Connection lost` whenever
    the write loses the race. Measured 2026-08-22 at roughly one full-suite run
    in two, green in isolation every time.

    Mirroring the dispatcher here costs a dozen lines and buys the assertions
    below their real subject: the argv and the message they check are composed
    the same way on both paths, but only this one is the path that ships.
    """

    def __init__(self) -> None:
        self._by_task: dict[str, Any] = {}

    def provide(self, *, task_id: str, provider: str, model: str,
                settings: BridgeSettings, mentor_triage: Any = None) -> Any:
        runner = self._by_task.get(task_id)
        if runner is None:
            runner, _router = _build_runner(
                provider=provider, model=model, settings=settings,
                mentor_triage=mentor_triage,
            )
            self._by_task[task_id] = runner
        return runner

    async def reset(self, *, task_id: str, provider: str, model: str,
                    settings: BridgeSettings, mentor_triage: Any = None) -> Any:
        """Drop the task's runner and build a FRESH one — dispatcher.reset_task_runner."""
        dead = self._by_task.pop(task_id, None)
        if dead is not None:
            close = getattr(dead, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()
        return self.provide(
            task_id=task_id, provider=provider, model=model,
            settings=settings, mentor_triage=mentor_triage,
        )


@pytest.fixture(autouse=True)
async def _reap_runners():  # noqa: ANN202 — pytest fixture
    _BUILT.clear()
    yield
    for runner in _BUILT:
        close = getattr(runner, "close", None)
        if close is not None:
            with contextlib.suppress(Exception):  # teardown is best-effort
                await close()
    _BUILT.clear()


def _request(**over: Any) -> RunPromptRequest:
    base: dict[str, Any] = {
        "task_id": "t-real",
        "message": "continue",
        "session_id": "",
        "provider": "claude-code",
        "model": "",
        "attachments": [],
        "mcp_config_path": "",
    }
    base.update(over)
    return RunPromptRequest(**base)


@pytest.mark.asyncio
class TestRealVendorProcess:
    async def test_a_healthy_turn_runs_end_to_end(
        self, stand: Path, transcript: Path,
    ) -> None:
        """The harness itself is honest: a real spawn, a real turn, real events.

        Without this, a recovery test could pass because NOTHING ran.
        """
        sender = _Sender()
        outcome = await run_prompt(
            _request(),
            work_dir=stand,
            send=sender,
            request_id="r-real-1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner,
        )
        assert outcome.error == ""
        seen = _read_transcript(transcript)
        assert any(r["kind"] == "spawn" for r in seen), "the vendor CLI really ran"
        asks = [r["content"] for r in seen if r["kind"] == "user_message"]
        assert asks == ["continue"]
        # The turn's tokens, read off the client's own result event by the real bridge, reach the
        # recorded terminal and the response: the fake reports one segment of 3 in / 1 out per turn.
        from betterproto import which_one_of

        events = [m.prompt_event for m in sender.sent if m.prompt_event is not None]
        terminals = [e.turn_complete for e in events
                     if which_one_of(e, "payload")[0] == "turn_complete" and e.turn_complete is not None]
        (usage,) = [t.usage for t in terminals]
        assert usage.reported is True
        assert [(m.model, m.input_tokens, m.output_tokens) for m in usage.models] == [("fake-model", 3, 1)]
        assert outcome.response.usage == usage

    async def test_a_dead_resume_restarts_with_the_brief_in_the_prompt(
        self, stand: Path, transcript: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The whole point, proven at the last seam.

        The first spawn carries ``--resume`` and dies the way a lost session
        dies. The second must carry NO ``--resume`` and must hand the model the
        task's own history — otherwise it starts on the bare prompt, which on
        2026-08-21 was the single word "continue" against 684 rows it could not
        see, and it went looking for context on the filesystem.
        """
        monkeypatch.setenv("FAKE_CLAUDE_RESUME_DIES", "1")
        brief = "[SESSION RECOVERY]\nYou were asked: study the subscription flow"
        sender = _Sender()
        runners = _PersistentRunners()
        outcome = await run_prompt(
            _request(session_id="gone-sess", session_recovery_brief=brief),
            work_dir=stand,
            send=sender,
            request_id="r-real-2",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_provider=runners.provide,
            runner_resetter=runners.reset,
        )
        assert outcome.error == ""

        seen = _read_transcript(transcript)
        spawns = [r for r in seen if r["kind"] == "spawn"]
        assert len(spawns) == 2, "one doomed attempt, one recovery"
        assert spawns[0]["resume"] == "gone-sess"
        assert spawns[1]["resume"] == "", "the retry must not resume a dead session"

        asks = [r["content"] for r in seen if r["kind"] == "user_message"]
        assert len(asks) == 1, "only the retry got as far as a user message"
        assert "[SESSION RECOVERY]" in asks[0]
        assert "study the subscription flow" in asks[0]
        # The user's own words survive — the brief is context, not a substitute.
        assert "continue" in asks[0]

    async def test_the_recovery_is_announced(
        self, stand: Path, transcript: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A silent recovery is why the incident took two days to notice."""
        monkeypatch.setenv("FAKE_CLAUDE_RESUME_DIES", "1")
        sender = _Sender()
        runners = _PersistentRunners()
        await run_prompt(
            _request(session_id="gone-sess", session_recovery_brief="[SESSION RECOVERY]\nx"),
            work_dir=stand,
            send=sender,
            request_id="r-real-3",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_provider=runners.provide,
            runner_resetter=runners.reset,
        )
        assert "session_recovered_from_transcript" in _warning_codes(sender)

    async def test_a_live_session_is_never_given_the_brief(
        self, stand: Path, transcript: Path,
    ) -> None:
        """The brief rides along on every turn and must only ever be USED on the
        recovery path. Repeating a task's history into a session that already
        has it costs context and confuses the model about what is new."""
        assert os.environ.get("FAKE_CLAUDE_RESUME_DIES") != "1"
        sender = _Sender()
        await run_prompt(
            _request(
                session_id="live-sess",
                message="carry on",
                session_recovery_brief="[SESSION RECOVERY]\nhistory",
            ),
            work_dir=stand,
            send=sender,
            request_id="r-real-4",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner,
        )
        asks = [
            r["content"] for r in _read_transcript(transcript)
            if r["kind"] == "user_message"
        ]
        assert asks == ["carry on"]
        assert "session_recovered_from_transcript" not in _warning_codes(sender)
