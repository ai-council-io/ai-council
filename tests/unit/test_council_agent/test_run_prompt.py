"""Unit tests for ``council_agent.handlers.run_prompt`` (P6.5, T6.10.b)."""
from __future__ import annotations

import asyncio
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import betterproto
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    MentorMessageEvent,
    PromptAttachment,
    RunPromptRequest,
)
from claude_bridge.claude_code_runner import _describe_result_error
from council_agent.handlers.run_prompt import run_prompt
from council_agent.mentor_supervisor import (
    MentorSupervisorHolder,
)
from council_agent.turn.context import HeldDirective, RunnerRegistry
from council_agent.turn.events import _serialize_event


class _Sender:
    """Capture every AgentMessage the handler emits via ``send``."""

    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


class _FakeRunner:
    """Runner-protocol stub.  Yields a fixed sequence of ``ServerMessage``.

    ``run_turn`` is a TRUE async generator (uses ``yield`` directly in the
    body) to match the protocol contract — production runners
    (``ClaudeCodeRunner``, ``CodexRunner``, ``GeminiCLIRunner``) are
    likewise async-gen functions.  Calling the method returns an
    async-generator object directly without ``await``.
    """

    def __init__(self, events: list[dict[str, Any]] | None = None) -> None:
        self.events = events or []
        self.cancel_calls = 0
        self.run_turn_kwargs: dict[str, Any] = {}
        self.permission_calls: list[tuple[str, str]] = []
        self.question_calls: list[tuple[str, str]] = []
        self.raise_on_run: Exception | None = None

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.run_turn_kwargs = kwargs
        if self.raise_on_run is not None:
            raise self.raise_on_run
        for e in self.events:
            yield e

    async def interject(self, content: str) -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None:
        self.cancel_calls += 1

    async def answer_permission(self, request_id: str, decision: str) -> None:
        self.permission_calls.append((request_id, decision))

    async def answer_question(self, question_id: str, answer: str) -> None:
        self.question_calls.append((question_id, answer))


def _settings_factory() -> Any:
    """Return a stub :class:`BridgeSettings`-shaped object — factory mutates fields."""
    class _Stub:
        claude_model = "claude-default"
        codex_model = "codex-default"
        gemini_model = "gemini-default"

    return _Stub()


def _build_runner_factory(runner: _FakeRunner) -> Any:
    """Return a fake ``runner_builder`` callable that yields the supplied runner."""
    def _builder(
        *, provider: str, model: str, settings: Any, log: Any = None,  # noqa: ARG001, ANN401
        mentor_decide: Any = None,  # noqa: ARG001, ANN401 — Mode 5; accepted + ignored by the stub
    ) -> tuple[_FakeRunner, None]:
        return runner, None
    return _builder


def _make_request(**overrides: Any) -> RunPromptRequest:  # noqa: ANN401
    base = {
        "task_id": "task-123",
        "message": "hello",
        "session_id": "",
        "provider": "claude-code",
        "model": "",
        "attachments": [],
        "mcp_config_path": "",
    }
    base.update(overrides)
    return RunPromptRequest(**base)


@pytest.fixture
def task_dir(tmp_path: Path) -> Path:
    """Create the expected ``<work_dir>/task-<id>`` so handlers don't reject."""
    d = tmp_path / "task-task-123"
    d.mkdir()
    return tmp_path


@pytest.mark.asyncio
class TestRunPromptValidation:
    async def test_empty_task_id_returns_error(self, task_dir: Path) -> None:
        registry: RunnerRegistry = {}
        outcome = await run_prompt(
            _make_request(task_id=""),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry=registry,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(_FakeRunner()),
        )
        assert outcome.error == "task_id is required"
        assert registry == {}

    async def test_bad_task_id_charset(self, task_dir: Path) -> None:
        outcome = await run_prompt(
            _make_request(task_id="../escape"),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(_FakeRunner()),
        )
        assert "disallowed characters" in outcome.error

    async def test_empty_provider_rejected(self, task_dir: Path) -> None:
        outcome = await run_prompt(
            _make_request(provider=""),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(_FakeRunner()),
        )
        assert outcome.error == "provider is required"

    async def test_empty_message_rejected(self, task_dir: Path) -> None:
        outcome = await run_prompt(
            _make_request(message=""),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(_FakeRunner()),
        )
        assert outcome.error == "message is required"

    async def test_missing_task_dir(self, tmp_path: Path) -> None:
        outcome = await run_prompt(
            _make_request(),
            work_dir=tmp_path,  # no task-task-123 subdir
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(_FakeRunner()),
        )
        assert "does not exist" in outcome.error


@pytest.mark.asyncio
class TestRunPromptStreaming:
    async def test_text_delta_serialized(self, task_dir: Path) -> None:
        runner = _FakeRunner(events=[{"type": "text_delta", "text": "hello"}])
        sender = _Sender()
        registry: RunnerRegistry = {}
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry=registry,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        from betterproto import which_one_of
        # The text_delta streams, then the turn terminalizes with a SYNTHETIC
        # turn_complete (the runner emitted no terminal of its own — 0-event
        # terminalization keeps the turn from being left non-terminal).
        kinds = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        assert kinds == ["text_delta", "turn_complete"]
        evt = sender.sent[0].prompt_event
        assert evt is not None
        assert evt.request_id == "r1"
        assert evt.text_delta is not None
        assert evt.text_delta.text == "hello"
        # Registry cleaned up by the finally block.
        assert registry == {}
        # Defensive cancel called even on success path.
        assert runner.cancel_calls == 1

    async def test_full_event_sequence(self, task_dir: Path) -> None:
        events = [
            {"type": "session_started", "session_id": "sess-1", "model": "sonnet"},
            {"type": "text_delta", "text": "hi"},
            {"type": "thinking_delta", "text": "thinking..."},
            {
                "type": "tool_start",
                "tool_use_id": "tu-1",
                "tool": "Read",
                "input": {"file_path": "/x"},
            },
            {
                "type": "tool_result",
                "tool_use_id": "tu-1",
                "content": "file content",
                "is_error": False,
            },
            {
                "type": "permission_request",
                "request_id": "perm-1",
                "prompt": "rm temp",
                "destructive": True,
            },
            {
                "type": "question_raised",
                "question_id": "q-1",
                "question": "which file?",
            },
            {"type": "warning", "message": "truncated", "code": "max_tokens_truncated"},
            {
                "type": "rate_limit_status",
                "status": "warning",
                "rate_limit_type": "five_hour",
                "resets_at": 1700000000,
                "is_using_overage": False,
                "overage_disabled_reason": "",
            },
            {
                "type": "turn_complete",
                "session_id": "sess-1",
                "duration_ms": 1500,
                "usage": {"reported": True, "models": [{
                    "model": "claude-sonnet-5-5", "input_tokens": 100, "output_tokens": 200,
                    "cache_creation_tokens": 50, "cache_read_tokens": 30,
                }]},
            },
        ]
        runner = _FakeRunner(events=events)
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        # All 10 events serialized (session_init excluded; nothing in
        # this fixture has type=session_init so count == len(events)).
        assert len(sender.sent) == 10

        # Spot-check each variant landed in the right oneof branch.
        # ``prompt_event`` is the AgentMessage oneof; the inner oneof
        # branches (text_delta, tool_start, …) are themselves Optional —
        # narrow with explicit asserts so pyright is happy.
        e0 = sender.sent[0].prompt_event
        e1 = sender.sent[1].prompt_event
        e2 = sender.sent[2].prompt_event
        e3 = sender.sent[3].prompt_event
        e4 = sender.sent[4].prompt_event
        e5 = sender.sent[5].prompt_event
        e6 = sender.sent[6].prompt_event
        e7 = sender.sent[7].prompt_event
        e8 = sender.sent[8].prompt_event
        e9 = sender.sent[9].prompt_event
        assert e0 is not None
        assert e1 is not None
        assert e2 is not None
        assert e3 is not None
        assert e4 is not None
        assert e5 is not None
        assert e6 is not None
        assert e7 is not None
        assert e8 is not None
        assert e9 is not None

        assert e0.session_started is not None
        assert e0.session_started.session_id == "sess-1"
        assert e1.text_delta is not None
        assert e1.text_delta.text == "hi"
        assert e2.thinking_delta is not None
        assert e2.thinking_delta.text == "thinking..."
        assert e3.tool_start is not None
        assert e3.tool_start.tool == "Read"
        assert "file_path" in e3.tool_start.input_json
        assert e4.tool_result is not None
        assert e4.tool_result.content == "file content"
        assert e5.permission_request is not None
        assert e5.permission_request.destructive is True
        assert e6.question_raised is not None
        assert e6.question_raised.question == "which file?"
        assert e7.warning is not None
        assert e7.warning.code == "max_tokens_truncated"
        assert e8.rate_limit_status is not None
        assert e8.rate_limit_status.status == "warning"
        assert e9.turn_complete is not None
        # The bridge's tokens by model thread through to the proto; no price rides the turn.
        usage = e9.turn_complete.usage
        assert usage.reported is True
        (model,) = usage.models
        assert (model.model, model.input_tokens, model.output_tokens, model.cache_creation_tokens,
                model.cache_read_tokens) == ("claude-sonnet-5-5", 100, 200, 50, 30)

        # Terminal RunPromptResponse picked up turn_complete metadata.
        assert outcome.response.session_id == "sess-1"
        assert outcome.response.usage.models[0].output_tokens == 200  # noqa: PLR2004
        assert outcome.response.duration_ms == 1500

    async def test_turn_complete_without_usage_is_unknown_not_zero(
        self, task_dir: Path,
    ) -> None:
        # A runner that reports no tokens (no usage block) leaves the turn's spend unknown:
        # ``reported`` false, no models — never zeros that read as a measurement.
        events = [
            {"type": "turn_complete", "session_id": "s", "duration_ms": 1},
        ]
        runner = _FakeRunner(events=events)
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        tcs = [
            m.prompt_event.turn_complete
            for m in sender.sent
            if m.prompt_event is not None and m.prompt_event.turn_complete is not None
        ]
        assert len(tcs) == 1
        assert tcs[0].usage.reported is False
        assert tcs[0].usage.models == []

    async def test_session_init_filtered(self, task_dir: Path) -> None:
        runner = _FakeRunner(events=[{"type": "session_init", "project_name": "p"}])
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # session_init has no PromptEvent analogue — silently dropped; the turn
        # still terminalizes with a synthetic turn_complete (no terminal of its own).
        from betterproto import which_one_of
        kinds = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        assert kinds == ["turn_complete"]
        assert outcome.error == ""

    async def test_unknown_event_emits_warning(self, task_dir: Path) -> None:
        runner = _FakeRunner(events=[{"type": "future_event_v2", "data": "x"}])
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        from betterproto import which_one_of
        # The warning streams, then a synthetic turn_complete terminalizes the turn.
        kinds = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        assert kinds == ["warning", "turn_complete"]
        evt = sender.sent[0].prompt_event
        assert evt is not None
        assert evt.warning is not None
        assert evt.warning.code == "unknown_event_type"

    async def test_interactive_prompt_flushes_through_buffer_while_parked(
        self, task_dir: Path,
    ) -> None:
        """A ``question_raised`` emitted BEFORE session_started (the chat-link
        re-auth card) must reach the UI immediately: the turn is BLOCKED awaiting
        the human's answer, so it never reaches ``produced_output`` and buffering
        it would deadlock (UI never shows the card → user can't answer → turn
        never unblocks). Regression for the worker-turn buffer path."""
        release = asyncio.Event()

        class _ParkingRunner(_FakeRunner):
            async def run_turn(  # type: ignore[no-untyped-def]
                self, **kwargs,  # noqa: ANN003
            ) -> AsyncIterator[Any]:
                self.run_turn_kwargs = kwargs
                yield {
                    "type": "question_raised",
                    "question_id": "reauth-1",
                    "question": '{"kind":"reauth","authorize_url":"https://x/oauth/authorize"}',
                }
                await release.wait()  # park, like reauth awaiting the pasted code

        runner = _ParkingRunner()
        sender = _Sender()
        task = asyncio.create_task(
            run_prompt(
                _make_request(),
                work_dir=task_dir,
                send=sender,
                request_id="r1",
                runner_registry={},
                settings_factory=_settings_factory,
                runner_builder=_build_runner_factory(runner),
            ),
        )
        try:
            for _ in range(300):  # the card must arrive WHILE the turn is parked
                if any(
                    m.prompt_event is not None
                    and m.prompt_event.question_raised is not None
                    and m.prompt_event.question_raised.question_id == "reauth-1"
                    for m in sender.sent
                ):
                    break
                await asyncio.sleep(0.01)
            else:
                msg = "question_raised was buffered, never flushed — deadlock"
                raise AssertionError(msg)
            assert not task.done()  # turn still parked awaiting the answer
        finally:
            release.set()
            await asyncio.wait_for(task, timeout=5)

    async def test_reauth_card_surfaced_before_turn(self, task_dir: Path) -> None:
        """``needs_reauth`` → the orchestrator drives the chat-link card via ``send``
        BEFORE the turn runs, so it reaches the UI even though the dead token is
        first hit by the internal (non-UI) mentor AUGMENT step. When creds STAY
        dead (user hasn't signed in), the turn terminalizes cleanly WITHOUT running
        the doomed worker."""

        class _ReauthRunner(_FakeRunner):
            def needs_reauth(self) -> bool:
                return True  # stays dead — user hasn't completed the card

            async def drive_chat_reauth(self):  # type: ignore[no-untyped-def]
                yield {
                    "type": "question_raised",
                    "question_id": "reauth-x",
                    "question": '{"kind":"reauth","authorize_url":"https://x/oauth/authorize"}',
                }

        runner = _ReauthRunner(events=[{"type": "text_delta", "text": "hi"}])
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        # The re-auth card is the FIRST event the UI sees (before the turn).
        first = sender.sent[0].prompt_event
        assert first is not None
        assert first.question_raised is not None
        assert first.question_raised.question_id == "reauth-x"
        assert "reauth" in first.question_raised.question
        # Turn terminalized cleanly and the doomed worker NEVER ran (no "hi").
        from betterproto import which_one_of
        kinds = [
            which_one_of(m.prompt_event, "payload")[0]
            for m in sender.sent
            if m.prompt_event is not None
        ]
        assert "turn_complete" in kinds  # terminalized
        assert "text_delta" not in kinds  # worker did NOT run (doomed)

    async def test_a_sign_in_open_elsewhere_defers_instead_of_finishing(
        self, task_dir: Path,
    ) -> None:
        """A turn that could not even ASK — because another turn's card holds the
        credentials lock — has not finished; it has not started. Reporting
        ``turn_complete`` there wrote a terminal for work that never ran and let
        Council count the prompt as delivered, which is how a user's message
        disappeared (2026-08-18, task 0b5ef2ec). It is DEFERRED: no terminal, and
        Council keeps the prompt."""

        class _BusyReauthRunner(_FakeRunner):
            def needs_reauth(self) -> bool:
                return True

            async def drive_chat_reauth(self):  # type: ignore[no-untyped-def]
                yield {
                    "type": "warning",
                    "code": "reauth_in_progress",
                    "message": "Sign-in already requested — finish the open card.",
                }

        runner = _BusyReauthRunner(events=[{"type": "text_delta", "text": "hi"}])
        sender = _Sender()
        registry: RunnerRegistry = {}
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry=registry,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )

        assert outcome.error == ""
        assert outcome.response.deferred_reason == "sign_in_in_progress"
        assert registry == {}, (
            "a deferred turn is re-dispatched under the SAME id — a leaked "
            "registry entry makes the idempotency guard refuse it as a "
            "redelivery, and the prompt never runs"
        )
        from betterproto import which_one_of
        kinds = [
            which_one_of(m.prompt_event, "payload")[0]
            for m in sender.sent
            if m.prompt_event is not None
        ]
        assert "warning" in kinds, "the user still sees why nothing is happening"
        assert "turn_complete" not in kinds, "nothing ran — nothing to terminalize"
        assert "text_delta" not in kinds

    async def test_a_waiting_turn_explains_itself_once_not_every_retry(
        self, task_dir: Path,
    ) -> None:
        """A deferred turn is re-offered under the SAME id every 30 s, and each
        offer lands back here. Said once the notice is information; said thirty
        times it is the reason nobody reads the chat."""

        class _BusyReauthRunner(_FakeRunner):
            def needs_reauth(self) -> bool:
                return True

            async def drive_chat_reauth(self):  # type: ignore[no-untyped-def]
                yield {
                    "type": "warning", "code": "reauth_in_progress",
                    "message": "Claude needs a sign-in, and the card is open "
                               "in another task.",
                }

        notices: set[str] = set()
        from betterproto import which_one_of

        async def _offer() -> list[str]:
            sender = _Sender()
            outcome = await run_prompt(
                _make_request(),
                work_dir=task_dir,
                send=sender,
                request_id="r1",
                runner_registry={},
                legs_started=set(),
                deferral_notices=notices,
                settings_factory=_settings_factory,
                runner_builder=_build_runner_factory(
                    _BusyReauthRunner(events=[{"type": "text_delta", "text": "hi"}]),
                ),
            )
            assert outcome.response.deferred_reason == "sign_in_in_progress"
            return [
                which_one_of(m.prompt_event, "payload")[0]
                for m in sender.sent
                if m.prompt_event is not None
            ]

        assert "warning" in await _offer(), "the first wait says why"
        assert "warning" not in await _offer(), "the second does not repeat it"
        assert "warning" not in await _offer()

    async def test_a_turn_hands_back_what_no_leg_ever_read(
        self, task_dir: Path,
    ) -> None:
        """The held-directive ledger lives in the agent's memory and dies with the
        turn. Whatever is still in it when the turn ends goes home to Council,
        which owns the queue and can still run it.

        A turn WITH legs drains the ledger itself; this is the net under every
        turn that ends before that — here, one stopped by dead credentials."""
        held = {"r1": [
            HeldDirective(prompt_request_id="msg-7", content="also check the hooks"),
        ]}

        class _DeadCredsRunner(_FakeRunner):
            def needs_reauth(self) -> bool:
                return True

            async def drive_chat_reauth(self):  # type: ignore[no-untyped-def]
                yield {
                    "type": "warning", "code": "reauth_failed",
                    "message": "Sign-in did not complete.",
                }

        runner = _DeadCredsRunner(events=[{"type": "text_delta", "text": "hi"}])
        registry: RunnerRegistry = {}
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry=registry,
            human_directives=held,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )

        assert [
            (u.prompt_request_id, u.content) for u in outcome.response.undelivered_messages
        ] == [("msg-7", "also check the hooks")]
        assert held == {}, "handed back, not held twice"
        assert registry == {}, "the gate cleans up after itself"

    async def test_a_turn_that_started_its_legs_is_marked_as_such(
        self, task_dir: Path,
    ) -> None:
        """The marker is what lets ``interject`` tell a turn that can still hear
        from one that is parked in a gate and never will."""
        legs: set[str] = set()
        seen: list[bool] = []

        class _WatchingRunner(_FakeRunner):
            async def run_turn(self, *a: object, **k: object):  # type: ignore[no-untyped-def]
                seen.append("r1" in legs)
                async for ev in super().run_turn(*a, **k):
                    yield ev

        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            legs_started=legs,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(
                _WatchingRunner(events=[{"type": "text_delta", "text": "hi"}]),
            ),
        )

        assert seen == [True], "marked before the first leg is driven"
        assert legs == set(), "and cleared with the turn"

    async def test_reauth_completed_then_turn_runs(self, task_dir: Path) -> None:
        """User signs in via the card → ``needs_reauth`` flips False → the turn runs
        normally with the fresh token (auto-resume)."""
        flag = {"dead": True}

        class _ReauthRunner(_FakeRunner):
            def needs_reauth(self) -> bool:
                return flag["dead"]

            async def drive_chat_reauth(self):  # type: ignore[no-untyped-def]
                yield {
                    "type": "question_raised",
                    "question_id": "reauth-x",
                    "question": '{"kind":"reauth","authorize_url":"https://x/oauth/authorize"}',
                }
                flag["dead"] = False  # the CLI exchanged the pasted code → fresh creds

        runner = _ReauthRunner(events=[{"type": "text_delta", "text": "hi"}])
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        from betterproto import which_one_of
        texts: list[str] = []
        for m in sender.sent:
            if m.prompt_event is None:
                continue
            name, value = which_one_of(m.prompt_event, "payload")
            if name == "text_delta" and value is not None:
                texts.append(value.text)
        assert "hi" in texts  # turn ran after successful re-auth

    async def test_the_signed_in_user_never_retypes_their_message(
        self, task_dir: Path,
    ) -> None:
        """The question a person actually asks at the card: "do I have to send
        it again?"

        No. The message is still in this handler's hands — the dispatch has not
        returned, it is parked inside the sign-in window — so the moment the
        credentials are fresh the SAME text is what the runner is driven with.
        Pinned by the message, not merely by "some output appeared": a turn that
        ran with a different or empty prompt would satisfy the weaker check and
        still have lost what the person wrote."""
        flag = {"dead": True}

        class _ReauthRunner(_FakeRunner):
            def needs_reauth(self) -> bool:
                return flag["dead"]

            async def drive_chat_reauth(self):  # type: ignore[no-untyped-def]
                yield {
                    "type": "question_raised", "question_id": "reauth-x",
                    "question": '{"kind":"reauth","authorize_url":"https://x/oauth/authorize"}',
                }
                yield {
                    "type": "question_outcome", "question_id": "reauth-x",
                    "status": "accepted", "message": "Signed in.",
                }
                flag["dead"] = False  # the pasted code was exchanged

        runner = _ReauthRunner(events=[{"type": "text_delta", "text": "ok"}])
        await run_prompt(
            _make_request(message="посмотри механизм подписки"),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )

        assert runner.run_turn_kwargs.get("message") == "посмотри механизм подписки"


@pytest.mark.asyncio
class TestRunnerRegistry:
    async def test_runner_registered_during_run(self, task_dir: Path) -> None:
        registry: RunnerRegistry = {}
        seen_during_run: dict[str, bool] = {}

        # Inject an event-yielding runner that captures registry state mid-flight.
        class _CapturingRunner(_FakeRunner):
            def __init__(self, reg: RunnerRegistry) -> None:
                super().__init__(events=[{"type": "text_delta", "text": "x"}])
                self._reg = reg

            async def run_turn(  # type: ignore[no-untyped-def]
                self, **kwargs,  # noqa: ANN003
            ) -> AsyncIterator[Any]:
                seen_during_run["had_runner"] = "r1" in self._reg
                for e in self.events:
                    yield e

        runner = _CapturingRunner(registry)
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry=registry,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert seen_during_run["had_runner"] is True
        # Cleaned up after run.
        assert registry == {}


@pytest.mark.asyncio
class TestRunPromptFailures:
    async def test_runner_raises_emits_error_event_and_terminal_error(
        self, task_dir: Path,
    ) -> None:
        runner = _FakeRunner()
        runner.raise_on_run = RuntimeError("boom")
        sender = _Sender()
        registry: RunnerRegistry = {}
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry=registry,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert "boom" in outcome.error
        assert "RuntimeError" in outcome.error
        # Streaming ErrorEvent emitted.
        assert len(sender.sent) == 1
        evt = sender.sent[0].prompt_event
        assert evt is not None
        assert evt.error is not None
        assert evt.error.code == "runner_failed"
        assert "boom" in evt.error.message
        # Cleanup ran.
        assert registry == {}
        assert runner.cancel_calls >= 1


class _StaleResumeRunner(_FakeRunner):
    """Two-attempt runner: first call simulates stale --resume, second succeeds.

    The first ``run_turn`` invocation yields a synthetic claude_error
    PromptEvent (mirrors what runner-core does on rc=1) and sets
    ``last_stderr`` to the literal claude CLI message that triggers the
    handler's auto-recovery.  The second invocation yields a normal
    session_started + text_delta + turn_complete sequence.
    """

    def __init__(self) -> None:
        super().__init__(events=[])
        self.calls: list[dict[str, Any]] = []
        self.last_stderr: str = ""
        self._second_attempt_events = [
            {"type": "session_started", "session_id": "sess-new", "model": "haiku"},
            {"type": "text_delta", "text": "4"},
            {
                "type": "turn_complete",
                "session_id": "sess-new",
                "duration_ms": 1200,
            },
        ]

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            self.last_stderr = (
                "No conversation found with session ID: stale-sess\n"
            )
            yield {
                "type": "error",
                "code": "claude_error",
                "message": "Unknown error",
            }
            return
        self.last_stderr = ""
        for e in self._second_attempt_events:
            yield e


class _DeadResumeRunner(_FakeRunner):
    """Persistent runner whose --resume is permanently stale: EVERY run_turn
    yields a synthetic claude_error + the 'no conversation found' stderr and opens
    no session. Re-driving it never recovers (mirrors the dead control-protocol
    subprocess after a cross-environment resume) — only a fresh runner does.
    """

    def __init__(self) -> None:
        super().__init__(events=[])
        self.calls = 0
        self.last_stderr = ""

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003, ARG002
    ) -> AsyncIterator[Any]:
        self.calls += 1
        self.last_stderr = "No conversation found with session ID: stale-sess\n"
        yield {"type": "error", "code": "claude_error", "message": "Unknown error"}


def _warning_codes(sender: Any) -> list[str]:  # noqa: ANN401
    """Warning codes seen on the wire.

    Goes through ``which_one_of``: betterproto RAISES on reading a oneof member
    that is not the one set, so a plain ``.warning.code`` blows up on the first
    ``session_started`` frame rather than skipping it.
    """
    from betterproto import which_one_of

    codes: list[str] = []
    for msg in sender.sent:
        if msg.prompt_event is None:
            continue
        name, payload = which_one_of(msg.prompt_event, "payload")
        if name == "warning" and payload is not None:
            codes.append(payload.code)
    return codes


@pytest.mark.asyncio
class TestRunPromptStaleResume:
    """Auto-recovery from stale --resume must hide the failed first
    attempt from the streaming UI — only the successful retry should
    show up on the wire.
    """

    async def test_stale_resume_first_attempt_error_is_swallowed(
        self, task_dir: Path,
    ) -> None:
        runner = _StaleResumeRunner()
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(session_id="stale-sess"),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""

        # Two attempts: first with --resume, second without.
        assert len(runner.calls) == 2
        assert runner.calls[0]["session_id"] == "stale-sess"
        assert runner.calls[1]["session_id"] is None

        # On the wire — only the retry's events.  The synthetic
        # ErrorEvent from the failed first attempt was buffered and
        # discarded; no claude_error frame must reach the UI.
        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        assert "error" not in types
        assert types == ["session_started", "text_delta", "turn_complete"]

        # Terminal RpcResponse reflects the retry only.
        assert outcome.response.session_id == "sess-new"

    async def test_stale_resume_rebuilds_persistent_runner(
        self, task_dir: Path,
    ) -> None:
        # PERSISTENT (sysbox) path: the persistent runner's --resume is stale (the
        # session lived in another environment) so its subprocess dies and can't be
        # revived. run_prompt must REBUILD a fresh runner via runner_resetter and
        # run the retry on THAT — not re-drive the dead one (which yields 0 events
        # again: the silent host→container transition hang).
        dead = _DeadResumeRunner()
        fresh = _RecordingRunner(events=list(_CLEAN_EVENTS))
        reset_calls: list[dict[str, Any]] = []

        def _provider(**_kw: Any) -> Any:  # noqa: ANN401
            return dead

        async def _resetter(**kw: Any) -> Any:  # noqa: ANN401
            reset_calls.append(kw)
            return fresh

        sender = _Sender()
        outcome = await run_prompt(
            _make_request(session_id="stale-sess"),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_provider=_provider,
            runner_resetter=_resetter,
        )
        assert outcome.error == ""
        # The dead runner was driven exactly once (stale), then a fresh runner was
        # built and ran the retry — proving we did NOT re-drive the dead one.
        assert dead.calls == 1
        assert len(reset_calls) == 1
        assert len(fresh.turn_messages) == 1
        assert fresh.turn_sessions[-1] is None  # retry runs fresh (no --resume)

        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        assert "error" not in types
        assert outcome.response.session_id == "sess-1"  # fresh runner's session

    async def test_zero_event_turn_emits_synthetic_turn_complete(
        self, task_dir: Path,
    ) -> None:
        # A worker turn that yields NO events (silent exit, nothing produced) must
        # still terminalize — run_prompt emits a synthetic turn_complete so the turn
        # is never left non-terminal (which would strand the UI / live-carry it out
        # of order on a task switch).
        runner = _RecordingRunner(events=[])  # worker produces nothing
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        assert "turn_complete" in types  # synthetic terminal so the turn settles
        assert "error" not in types

    async def test_recovery_brief_is_spliced_into_the_retry(
        self, task_dir: Path,
    ) -> None:
        """The retry runs on an EMPTY conversation — give it the task back.

        Without this the model gets whatever the user typed and nothing else.
        On 2026-08-21 that was one word ("продолжи") against 684 persisted rows
        it could not see; it went looking for context on disk and found another
        task's plan. The brief is what makes the restart a recovery.
        """
        dead = _DeadResumeRunner()
        fresh = _RecordingRunner(events=list(_CLEAN_EVENTS))

        def _provider(**_kw: Any) -> Any:  # noqa: ANN401
            return dead

        async def _resetter(**_kw: Any) -> Any:  # noqa: ANN401
            return fresh

        sender = _Sender()
        outcome = await run_prompt(
            _make_request(
                session_id="stale-sess",
                message="continue",
                session_recovery_brief="[SESSION RECOVERY]\nyou were asked X",
            ),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_provider=_provider,
            runner_resetter=_resetter,
        )
        assert outcome.error == ""
        retry_message = fresh.turn_messages[-1] or ""
        assert "[SESSION RECOVERY]" in retry_message
        assert "you were asked X" in retry_message
        # The user's own words survive — the brief is context, not a substitute.
        assert "continue" in retry_message

    async def test_recovery_is_announced_in_the_transcript(
        self, task_dir: Path,
    ) -> None:
        """A silent recovery is why the incident took two days to see.

        The drop lived in a server log, so the chat showed an agent that simply
        started doing something else. It has to say so where a person reads.
        """
        dead = _DeadResumeRunner()
        fresh = _RecordingRunner(events=list(_CLEAN_EVENTS))

        def _provider(**_kw: Any) -> Any:  # noqa: ANN401
            return dead

        async def _resetter(**_kw: Any) -> Any:  # noqa: ANN401
            return fresh

        sender = _Sender()
        await run_prompt(
            _make_request(
                session_id="stale-sess",
                session_recovery_brief="[SESSION RECOVERY]\nhistory",
            ),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_provider=_provider,
            runner_resetter=_resetter,
        )
        codes = _warning_codes(sender)
        assert "session_recovered_from_transcript" in codes

    async def test_a_healthy_turn_carries_no_brief_and_no_notice(
        self, task_dir: Path,
    ) -> None:
        """The brief rides along on every turn but must only ever be USED on the
        recovery path — repeating a task's history into a live session would
        both cost context and confuse a model that already has it."""
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        sender = _Sender()
        await run_prompt(
            _make_request(
                session_id="live-sess",
                message="carry on",
                session_recovery_brief="[SESSION RECOVERY]\nhistory",
            ),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert all(
            "[SESSION RECOVERY]" not in (m or "")
            for m in runner.turn_messages
        )
        codes = _warning_codes(sender)
        assert "session_recovered_from_transcript" not in codes

    async def test_recovery_without_a_brief_still_retries(
        self, task_dir: Path,
    ) -> None:
        """Council could not build one — the turn must still self-heal.

        Degrading to today's behaviour is fine. Failing the turn because a
        summary could not be assembled is not.
        """
        dead = _DeadResumeRunner()
        fresh = _RecordingRunner(events=list(_CLEAN_EVENTS))

        def _provider(**_kw: Any) -> Any:  # noqa: ANN401
            return dead

        async def _resetter(**_kw: Any) -> Any:  # noqa: ANN401
            return fresh

        sender = _Sender()
        outcome = await run_prompt(
            _make_request(session_id="stale-sess", session_recovery_brief=""),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_provider=_provider,
            runner_resetter=_resetter,
        )
        assert outcome.error == ""
        assert fresh.turn_sessions[-1] is None

    async def test_non_stale_first_attempt_error_still_surfaces(
        self, task_dir: Path,
    ) -> None:
        """If the first attempt fails for a reason other than a stale
        session id (e.g. quota error, network blip), the buffered
        events MUST be flushed — silently swallowing them would hide
        real failures.
        """

        class _QuotaErrorRunner(_FakeRunner):
            def __init__(self) -> None:
                super().__init__(events=[])
                self.last_stderr = "rate limit exceeded\n"
                self.calls = 0

            async def run_turn(  # type: ignore[no-untyped-def]
                self, **kwargs,  # noqa: ANN003, ARG002
            ) -> AsyncIterator[Any]:
                self.calls += 1
                yield {
                    "type": "error",
                    "code": "claude_error",
                    "message": "quota exceeded",
                }

        runner = _QuotaErrorRunner()
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(session_id="some-sess"),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )

        # Only one attempt — handler does NOT retry on non-stale stderr.
        assert runner.calls == 1
        assert outcome.error == ""
        # The buffered ErrorEvent was flushed: user sees the real failure.
        assert len(sender.sent) == 1
        evt = sender.sent[0].prompt_event
        assert evt is not None
        assert evt.error is not None
        assert evt.error.message == "quota exceeded"


class _Resume401Runner(_FakeRunner):
    """First attempt: simulates Anthropic 401 ``api_retry`` events
    (Finding #2) — the stale-resume session is gone Anthropic-side, so
    the SDK retries 2x then gives up without emitting ``session_started``.
    Second attempt (without --resume): succeeds normally.

    Stderr is intentionally empty — the only signal is the api_retry
    warning stream, exactly like the live reproducer.
    """

    def __init__(self) -> None:
        super().__init__(events=[])
        self.calls: list[dict[str, Any]] = []
        self.last_stderr: str = ""
        self._second_attempt_events = [
            {"type": "session_started", "session_id": "sess-new", "model": "haiku"},
            {"type": "text_delta", "text": "ok"},
            {
                "type": "turn_complete",
                "session_id": "sess-new",
                "duration_ms": 800,
            },
        ]

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            # Mirror the live Anthropic SDK behaviour: 2 api_retry
            # warnings then a synthetic error PromptEvent for rc=1.
            # No session_started ever lands.
            yield {
                "type": "warning",
                "code": "api_retry_401",
                "message": "Anthropic API retry attempt 1/10 after status 401",
            }
            yield {
                "type": "warning",
                "code": "api_retry_401",
                "message": "Anthropic API retry attempt 2/10 after status 401",
            }
            yield {
                "type": "error",
                "code": "claude_error",
                "message": "authentication_failed",
            }
            return
        for e in self._second_attempt_events:
            yield e


@pytest.mark.asyncio
class TestRunPromptStaleResumeAuth401(TestRunPromptStaleResume):
    """Finding #2: Anthropic 401 api_retry on a turn that passed
    ``--resume <id>`` is the same operational signal as the stderr-
    based stale-session probe — the resumed conversation is gone
    Anthropic-side and the only recovery is a fresh turn.
    """

    async def test_401_api_retry_on_resume_triggers_silent_retry(
        self, task_dir: Path,
    ) -> None:
        runner = _Resume401Runner()
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(session_id="stale-sess"),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        assert len(runner.calls) == 2
        assert runner.calls[0]["session_id"] == "stale-sess"
        assert runner.calls[1]["session_id"] is None

        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        # First attempt buffered + discarded (no session_started, only
        # warnings + synthetic error); UI sees the retry only.
        assert types == ["session_started", "text_delta", "turn_complete"]
        assert outcome.response.session_id == "sess-new"

    async def test_fresh_401_with_session_id_but_no_output_retries(
        self, task_dir: Path,
    ) -> None:
        """Regression (2026-05-28): the Claude CLI stamps a session_id
        onto its init/result envelope even when the FIRST inference call
        401s on an expired OAuth token and the turn produces zero
        content.  The old guard keyed on ``state.session_id`` and so
        skipped the retry, surfacing the raw 401 to the operator.  The
        guard now keys on ``produced_output`` — a turn that emitted a
        session_started but no text/tool/turn_complete is still
        retryable.
        """

        class _FreshSession401Runner(_FakeRunner):
            def __init__(self) -> None:
                super().__init__(events=[])
                self.calls: list[dict[str, Any]] = []
                self.last_stderr = ""
                self._ok = [
                    {"type": "session_started", "session_id": "sess-ok"},
                    {"type": "text_delta", "text": "done"},
                    {"type": "turn_complete", "session_id": "sess-ok",
                     "duration_ms": 700},
                ]

            async def run_turn(  # type: ignore[no-untyped-def]
                self, **kwargs,  # noqa: ANN003
            ) -> AsyncIterator[Any]:
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    # CLI opens a session, then the inference 401s —
                    # session_started fires but NO content follows.
                    yield {"type": "session_started", "session_id": "sess-doomed"}
                    yield {
                        "type": "error",
                        "code": "claude_error",
                        "message": (
                            "Failed to authenticate. API Error: 401 "
                            '{"type":"error","error":'
                            '{"type":"authentication_error"}}'
                        ),
                    }
                    return
                for e in self._ok:
                    yield e

        runner = _FreshSession401Runner()
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),  # fresh, no --resume
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        assert len(runner.calls) == 2  # 401 attempt swallowed, retry succeeded
        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        # First-attempt session_started + error swallowed; user sees only
        # the successful retry.
        assert types == ["session_started", "text_delta", "turn_complete"]
        assert outcome.response.session_id == "sess-ok"

    async def test_401_api_retry_without_resume_triggers_one_retry(
        self, task_dir: Path,
    ) -> None:
        """Fresh-session 401 covers the OAuth-refresh-race case:
        Claude Code CLI's first inference call after access_token expiry
        sometimes leaks through with the stale token before the refresh
        persists, and Anthropic 401s.  Per the
        ``claude-code-oauth-first-turn-after-expiry-race`` knowledge
        entry the handler retries once on a fresh state; the retry sends
        with the now-refreshed token and succeeds.  User should see only
        the successful attempt — the first-attempt 401 noise stays
        buffered and discarded.
        """
        sender = _Sender()
        runner = _Resume401Runner()
        outcome = await run_prompt(
            _make_request(),  # session_id="" → fresh
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        assert len(runner.calls) == 2  # first failed, second succeeded
        # Retry must come WITHOUT --resume.
        assert runner.calls[1].get("session_id") in (None, "")
        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        # First-attempt warnings + error swallowed; user sees the
        # successful retry only.
        assert types == ["session_started", "text_delta", "turn_complete"]
        assert outcome.response.session_id == "sess-new"

    async def test_terminal_403_claude_error_triggers_retry(
        self, task_dir: Path,
    ) -> None:
        """The 403 ``Request not allowed`` case observed 2026-05-27 in
        the workspace E2E: Claude CLI emits NO ``api_retry_*`` warnings,
        just a terminal ``claude_error`` whose message says
        ``Failed to authenticate. API Error: 403 …``.  The SDK gave up
        immediately without retrying.  The handler must detect the
        terminal-auth-error pattern via ``_is_retryable_auth_failure``
        and retry once on a fresh state.
        """

        class _Terminal403Runner(_FakeRunner):
            def __init__(self) -> None:
                super().__init__(events=[])
                self.calls: list[dict[str, Any]] = []
                self.last_stderr = ""
                self._success_events = [
                    {"type": "session_started", "session_id": "sess-new"},
                    {"type": "text_delta", "text": "ok"},
                    {
                        "type": "turn_complete",
                        "session_id": "sess-new",
                                "duration_ms": 500,
                    },
                ]

            async def run_turn(  # type: ignore[no-untyped-def]
                self, **kwargs,  # noqa: ANN003
            ) -> AsyncIterator[Any]:
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    yield {
                        "type": "error",
                        "code": "claude_error",
                        "message": (
                            "Failed to authenticate. API Error: 403 "
                            '{"error":{"type":"forbidden","message":"Request not allowed"}}'
                        ),
                    }
                    return
                for e in self._success_events:
                    yield e

        runner = _Terminal403Runner()
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),  # session_id="" → fresh
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        assert len(runner.calls) == 2  # first failed terminally, second succeeded
        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        # First-attempt terminal error swallowed; user sees only the
        # successful retry.
        assert types == ["session_started", "text_delta", "turn_complete"]
        assert outcome.response.session_id == "sess-new"

    async def test_401_api_retry_without_resume_double_fail_surfaces_error(
        self, task_dir: Path,
    ) -> None:
        """If the retry ALSO 401s (creds genuinely broken, not a race),
        the user must see the error — silent failure would leave them
        staring at an empty chat with no signal.  ``is_final_attempt``
        on the retry forces the buffer to flush its events to the UI
        even though the will-retry probe would normally discard them.
        """

        class _Always401Runner(_FakeRunner):
            def __init__(self) -> None:
                super().__init__(events=[])
                self.last_stderr = ""
                self.calls = 0

            async def run_turn(  # type: ignore[no-untyped-def]
                self, **kwargs,  # noqa: ANN003, ARG002
            ) -> AsyncIterator[Any]:
                self.calls += 1
                yield {
                    "type": "warning",
                    "code": "api_retry_401",
                    "message": "Anthropic API retry attempt 1/10 after status 401",
                }
                yield {
                    "type": "error",
                    "code": "claude_error",
                    "message": "authentication_failed",
                }

        runner = _Always401Runner()
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),  # session_id="" → fresh
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        # Exactly two attempts — never a third.  The retry is the
        # final attempt; further retries are not chained.
        assert runner.calls == 2
        from betterproto import which_one_of

        types = [
            which_one_of(e.prompt_event, "payload")[0]
            for e in sender.sent
            if e.prompt_event is not None
        ]
        # The retry's buffer flushes on terminal failure
        # (is_final_attempt=True), so the user sees the warning + error
        # from the second attempt.
        assert types == ["warning", "error"]


@pytest.mark.asyncio
class TestSerializeEvent:
    """Direct tests on the _serialize_event helper for edge cases."""

    async def test_tool_start_input_serialized_as_json(self) -> None:
        from council_agent.turn.events import _TurnState

        msg = {
            "type": "tool_start",
            "tool_use_id": "tu",
            "tool": "Bash",
            "input": {"command": "echo hi", "timeout": 30},
        }
        evt = _serialize_event(
            msg, request_id="r1", state=_TurnState(),  # type: ignore[arg-type]
        )
        assert evt is not None
        assert evt.tool_start is not None
        # Round-trip JSON check — the wire encoding is opaque-but-parseable.
        import json
        decoded = json.loads(evt.tool_start.input_json)
        assert decoded == {"command": "echo hi", "timeout": 30}


@pytest.mark.asyncio
class TestAttachmentsForwarded:
    async def test_attachments_translated_to_runner_tuples(
        self, task_dir: Path,
    ) -> None:
        runner = _FakeRunner(events=[])
        await run_prompt(
            _make_request(
                attachments=[
                    PromptAttachment(
                        path="/x.png",
                        mime_type="image/png",
                        original_filename="x.png",
                    ),
                ],
            ),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # Runner saw the tuple-shaped attachments.
        assert runner.run_turn_kwargs["attachment_paths"] == [
            ("/x.png", "image/png", "x.png"),
        ]

    async def test_no_attachments_passes_none(self, task_dir: Path) -> None:
        runner = _FakeRunner(events=[])
        await run_prompt(
            _make_request(attachments=[]),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert runner.run_turn_kwargs["attachment_paths"] is None

    async def test_no_dollar_cap_reaches_the_runner(self, task_dir: Path) -> None:
        # A task's budget is token caps by kind, checked by Council before the turn; nothing in
        # dollars reaches the runner (owner decision 2026-10-28).
        runner = _FakeRunner(events=[])
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert "max_budget_usd" not in runner.run_turn_kwargs


_CLEAN_EVENTS = [
    {"type": "session_started", "session_id": "sess-1", "model": "sonnet"},
    {"type": "text_delta", "text": "done"},
    {"type": "turn_complete", "session_id": "sess-1", "duration_ms": 1},
]


class _RecordingRunner(_FakeRunner):
    """FakeRunner that records the message + session_id of every run_turn call."""

    def __init__(self, events: list[dict[str, Any]] | None = None) -> None:
        super().__init__(events)
        self.turn_messages: list[str | None] = []
        self.turn_sessions: list[str | None] = []
        self.turn_perms: list[str] = []

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.run_turn_kwargs = kwargs
        self.turn_messages.append(kwargs.get("message"))
        self.turn_sessions.append(kwargs.get("session_id"))
        self.turn_perms.append(kwargs.get("permission_mode_override", ""))
        for e in self.events:
            yield e


def _session_ask_builder_final_dies(exc_text: str = "403 Request not allowed") -> Any:  # noqa: ANN401
    """Like :func:`_fake_session_ask_builder`, but FINAL always raises.

    Reproduces the 2026-08-01 shape: a mentor session that answered every earlier
    job and then refused on the closing one.
    """
    def _build(**_kw: Any) -> Any:  # noqa: ANN401
        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            await asyncio.sleep(0)
            if "JOB: FINAL" in message:
                raise RuntimeError(exc_text)
            if "JOB: AUGMENT" in message:
                return "MUTATES: yes\nNONE", session_id or "mentor-sess-1"
            return "ON-TRACK", session_id or "mentor-sess-1"
        return _ask
    return _build


def _fake_session_ask_builder(  # noqa: ANN401
    *, augment: str = "MUTATES: yes\nNONE",
    watch: str = "ON-TRACK", triage: str = "APPROVE", final: str = "ON-TRACK",
    review: str = "NO FINDINGS",
) -> Any:
    """Patch target for ``build_mentor_session_ask``.

    Returns a ``MentorAsk`` that branches on the JOB marker in the message — the
    persistent mentor session handles AUGMENT / WATCH / TRIAGE / FINAL over ONE
    conversation, so a single ``_ask`` serves all of them. It yields once (like a
    real subprocess turn) and echoes a stable session id so resume threading is
    exercised.
    """
    def _build(**_kw: Any) -> Any:  # noqa: ANN401
        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            await asyncio.sleep(0)
            if "JOB: AUGMENT" in message:
                reply = augment
            elif "JOB: WATCH" in message:
                reply = watch
            elif "JOB: TRIAGE" in message:
                reply = triage
            elif "JOB: REVIEW" in message:
                reply = review
            elif "JOB: FINAL" in message:
                reply = final
            else:
                reply = ""
            return reply, session_id or "mentor-sess-1"
        return _ask
    return _build


def _failing_then_ok_session_ask_builder(  # noqa: ANN401
    *, fail_times: int, ok_augment: str = "MUTATES: no\nNONE",
) -> Any:
    """Patch target for ``build_mentor_session_ask`` that FAILS the first
    ``fail_times`` AUGMENT calls (simulating a transient mentor failure, e.g. an
    OAuth-401-after-idle), then succeeds. The failure counter lives in the OUTER
    closure so it persists across the session REBUILDS run_prompt does on each
    retry (each rebuild calls this factory's ``_build`` again)."""
    state = {"augment_calls": 0}

    def _build(**_kw: Any) -> Any:  # noqa: ANN401
        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            await asyncio.sleep(0)
            if "JOB: AUGMENT" in message:
                state["augment_calls"] += 1
                if state["augment_calls"] <= fail_times:
                    raise RuntimeError("API Error: 401 authentication_error")
                return ok_augment, session_id or "mentor-sess-1"
            return "", session_id or "mentor-sess-1"
        return _ask
    return _build


def _revoked_session_ask_builder() -> Any:  # noqa: ANN401
    """AUGMENT always fails the way a SERVER-SIDE revoked token fails: the
    credentials on disk look fine, so only the attempt can reveal it."""
    def _build(**_kw: Any) -> Any:  # noqa: ANN401
        async def _ask(session_id: str, message: str) -> tuple[str, str]:
            await asyncio.sleep(0)
            if "JOB: AUGMENT" in message:
                # Worded by the producer itself, so the text cannot drift from
                # what a real failed turn yields.
                raise RuntimeError(_describe_result_error({
                    "type": "result", "subtype": "success", "is_error": True,
                    "result": "Failed to authenticate. API Error: 401 "
                              "OAuth access token has been revoked.",
                }))
            return "", session_id or "mentor-sess-1"
        return _ask
    return _build


def _terminal_error_codes(sender: _Sender) -> list[str]:
    """Collect the ``code`` of every terminal ``error`` PromptEvent."""
    codes: list[str] = []
    for m in sender.sent:
        ev = m.prompt_event
        if ev is None:
            continue
        name, value = betterproto.which_one_of(ev, "payload")
        if name == "error" and value is not None:
            codes.append(value.code)
    return codes


def _mentor_rows(sender: _Sender, variant: str) -> list[str]:
    """Collect the contents of every ``mentor_message`` row of ``variant``."""
    rows: list[str] = []
    for m in sender.sent:
        ev = m.prompt_event
        if ev is None:
            continue
        # PromptEvent.payload is a betterproto oneof — accessing an unset member
        # raises, so resolve the active field via which_one_of.
        name, value = betterproto.which_one_of(ev, "payload")
        if name == "mentor_message" and value is not None and value.variant == variant:
            rows.append(value.content)
    return rows


def _mentor_notes(sender: _Sender) -> list[str]:
    return _mentor_rows(sender, "note")


class _WriteThenSleepRunner(_RecordingRunner):
    """Worker stub: the FIRST turn writes a file then idles briefly (long enough for
    the background mentor WATCH eval to finish); later turns (the mentor's steer
    re-drive) just complete with no write — so the steer loop converges after one
    delivery and the test is deterministic."""

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.run_turn_kwargs = kwargs
        first = not self.turn_messages
        self.turn_messages.append(kwargs.get("message"))
        self.turn_sessions.append(kwargs.get("session_id"))
        self.turn_perms.append(kwargs.get("permission_mode_override", ""))
        yield {"type": "session_started", "session_id": "sess-1", "model": "sonnet"}
        if first:
            yield {
                "type": "tool_start", "tool_use_id": "t1", "tool": "Write",
                "input": {"file_path": "x.py", "content": "print(1)"},
            }
            # Give the background mentor eval real time to run to completion.
            await asyncio.sleep(0.05)
        yield {
            "type": "turn_complete", "session_id": "sess-1",
            "duration_ms": 1,
        }


class _SpawnSubagentRunner(_RecordingRunner):
    """Worker stub whose first turn DELEGATES to a sub-agent and writes nothing.

    The shape that slipped past the mentor live on 2026-07-27: a planning turn
    spawns agents, produces no file-write, so a write-gated feed schedules no
    evaluation at all.
    """

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.run_turn_kwargs = kwargs
        first = not self.turn_messages
        self.turn_messages.append(kwargs.get("message"))
        self.turn_sessions.append(kwargs.get("session_id"))
        yield {"type": "session_started", "session_id": "sess-1", "model": "sonnet"}
        if first:
            yield {
                "type": "tool_start", "tool_use_id": "t1", "tool": "Agent",
                "input": {"description": "explore the dialog"},
            }
            await asyncio.sleep(0.05)  # let the background eval finish
        yield {
            "type": "turn_complete", "session_id": "sess-1",
            "duration_ms": 1,
        }


class _WriteThenSteerWithoutTerminalRunner(_RecordingRunner):
    """First turn writes + terminalizes; the STEERED continuation never does.

    Reproduces the live gap: the re-driven turn streamed real work and ended
    without its own ``turn_complete``, so the turn's last terminal row sat before
    the steer while the worker kept going.
    """

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs,  # noqa: ANN003
    ) -> AsyncIterator[Any]:
        self.run_turn_kwargs = kwargs
        first = not self.turn_messages
        self.turn_messages.append(kwargs.get("message"))
        self.turn_sessions.append(kwargs.get("session_id"))
        yield {"type": "session_started", "session_id": "sess-1", "model": "sonnet"}
        if first:
            yield {
                "type": "tool_start", "tool_use_id": "t1", "tool": "Write",
                "input": {"file_path": "x.py", "content": "print(1)"},
            }
            await asyncio.sleep(0.05)
            yield {
                "type": "turn_complete", "session_id": "sess-1",
                "duration_ms": 1,
            }
            return
        # The steered continuation: real output, NO terminal frame.
        yield {"type": "text_delta", "text": "applying the correction"}


def _payload_kinds(sender: _Sender) -> list[str]:
    """The active oneof member of every streamed PromptEvent, in order."""
    kinds: list[str] = []
    for m in sender.sent:
        ev = m.prompt_event
        if ev is None:
            continue
        name, _ = betterproto.which_one_of(ev, "payload")
        kinds.append(name)
    return kinds


@pytest.mark.asyncio
class TestLiveMentor:
    """The live PARALLEL mentor: AUGMENT primes the turn, the worker runs ONCE (no
    post-turn review loop), and a watch-flagged steer surfaces (here as a turn-end
    note, since the fake runner hits no real mutation boundary to deliver it at)."""

    async def test_mutating_task_runs_in_plan_mode_single_turn(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # Mutating task → ONE worker turn in plan mode (triage approves inline + the
        # worker executes in the SAME persistent turn). The review loop is gone, so
        # there is NO post-turn re-drive — exactly one run_turn.
        assert runner.turn_perms == ["plan"]
        assert len(runner.turn_messages) == 1
        assert _mentor_notes(sender) == []

    async def test_non_mutating_task_runs_default_mode(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: no\nNONE"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # Pure Q&A → no plan gate, a single execute turn in the default mode, no steer.
        assert runner.turn_perms == [""]
        assert len(runner.turn_messages) == 1
        assert _mentor_notes(sender) == []

    async def test_augment_notes_prepended_and_emitted(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\n- use the grpc helper"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # The mentor's notes are prepended to the worker's brief (intent preserved),
        # and surfaced as a "mentor → worker" improved row.
        assert "use the grpc helper" in (runner.turn_messages[0] or "")
        improved = _mentor_rows(sender, "improved")
        assert any("use the grpc helper" in c for c in improved)

    async def test_augment_none_emits_checked_row(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Mentor ran cleanly but had nothing to add (NONE). It MUST still surface a
        # compact "checked" row so the user can see the mentor was consulted — the
        # old silent path was read as "the mentor never ran".
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: no\nNONE"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert len(_mentor_rows(sender, "checked")) == 1
        # The worker still runs (mentor had nothing to flag, not a failure).
        assert len(runner.turn_messages) == 1

    async def test_mentor_augment_retries_then_succeeds(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Transient mentor failure (e.g. OAuth-401-after-idle) must be RETRIED with
        # a fresh session — never silently swallowed. Two failures → two visible
        # "retry" rows → third attempt succeeds → the worker runs normally.
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _failing_then_ok_session_ask_builder(fail_times=2),
        )
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        assert len(_mentor_rows(sender, "retry")) == 2
        # Recovered → worker ran once; no terminal error.
        assert len(runner.turn_messages) == 1
        assert "mentor_unavailable" not in _terminal_error_codes(sender)

    async def test_a_revoked_token_stops_after_the_first_attempt(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Server-side revocation looks healthy on disk, so it costs one attempt
        to learn — and exactly one."""
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _revoked_session_ask_builder(),
        )
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert _mentor_rows(sender, "retry") == []
        assert "mentor_auth_unrecoverable" in _terminal_error_codes(sender)
        assert any("revoked" in r for r in _mentor_rows(sender, "error"))
        assert runner.turn_messages == []
        assert outcome.error != ""

    async def test_an_ordinary_401_still_retries(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The regression guard: a bare 401 is the idle-token case the retry
        loop was built for. Classifying it as terminal would undo that fix."""
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _failing_then_ok_session_ask_builder(fail_times=2),
        )
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert outcome.error == ""
        assert len(_mentor_rows(sender, "retry")) == 2
        assert len(runner.turn_messages) == 1

    async def test_mentor_augment_halts_after_three_failures(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The mentor is a HARD dependency. After 3 failed attempts the turn HALTS:
        # a visible "error" row + a terminal mentor_unavailable error, and the
        # worker NEVER runs unsupervised. The user re-sends to retry.
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _failing_then_ok_session_ask_builder(fail_times=99),
        )
        registry: dict[str, Any] = {}
        sender = _Sender()
        outcome = await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry=registry,
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # 2 retry rows (attempts 1+2) + 1 terminal error row (attempt 3 exhausted).
        assert len(_mentor_rows(sender, "retry")) == 2
        assert len(_mentor_rows(sender, "error")) == 1
        # Worker never ran; turn halted with a surfaced error.
        assert runner.turn_messages == []
        assert "mentor_unavailable" in _terminal_error_codes(sender)
        assert outcome.error != ""
        # The aborted turn's runner is dropped from the registry.
        assert "r1" not in registry

    async def test_live_steer_delivered_as_worker_message(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A file-write schedules a background WATCH eval; the mentor flags a steer.
        # It is delivered the mode-independent way — a follow-up MESSAGE to the worker
        # (re-drive) at the turn boundary, NOT a can_use_tool deny — and surfaced in
        # chat as a mentor → worker row. The steer turn does no write → converges.
        steer = "STEER: roll back x.py — use the shared helper instead"
        correction = "roll back x.py — use the shared helper instead"
        runner = _WriteThenSleepRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", watch=steer),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # Worker turn + ONE steer re-drive (the steer turn writes nothing → loop ends).
        assert len(runner.turn_messages) == 2
        # The steer reached the worker as the follow-up message (the correction text).
        assert runner.turn_messages[-1] == correction
        assert runner.turn_sessions[-1] == "sess-1"  # resumed the worker session
        # And it was surfaced live as a mentor → worker note.
        assert _mentor_notes(sender) == [correction]
        # The steer turn drew a clean verdict, and that is stated. This used to assert
        # silence on the reasoning that the note row already showed the mentor active —
        # but a note shows it OBJECTED, not that the objection was ever satisfied, and a
        # reader who only ever sees the rejection has no way to tell a corrected turn
        # from an abandoned one.
        rows = _mentor_rows(sender, "review_ok")
        assert len(rows) == 1
        assert "steered 1x" in rows[0]

    async def test_subagent_spawn_without_any_write_is_steered(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Delegating to an agent team violates the solo-execution MUST. Before the
        # feed was widened this turn was completely unsupervised: no file-write, so
        # no WATCH eval ever ran — the mentor's own AUGMENT had forbidden delegation
        # in the same turn and it still went unnoticed (live 2026-07-27).
        steer = "STEER: stop delegating — do the research yourself"
        correction = "stop delegating — do the research yourself"
        runner = _SpawnSubagentRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", watch=steer),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert _mentor_notes(sender) == [correction]
        assert runner.turn_messages[-1] == correction

    async def test_steered_turn_without_its_own_terminal_still_terminalizes(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # ADR-043 I3: the completion oracle is the PERSISTED terminal row, so the
        # turn's LAST row must be terminal. Live 2026-07-27 the steered continuation
        # streamed 178 events over 13 minutes and emitted no terminal frame; because
        # the pre-steer turn had already set `terminal_emitted`, the synthetic
        # fallback stayed silent and the turn read as finished while the worker was
        # still writing files.
        runner = _WriteThenSteerWithoutTerminalRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE",
                watch="STEER: fix it properly",
                final="ON-TRACK",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert len(runner.turn_messages) == 2, "the steer must have re-driven the worker"
        kinds = _payload_kinds(sender)
        # The steered continuation's own output landed…
        assert "text_delta" in kinds
        # …and the LAST thing the UI sees is terminal, not the pre-steer one.
        assert kinds[-1] == "turn_complete"
        assert kinds.index("mentor_message") < len(kinds) - 1

    async def test_on_track_watch_emits_review_ok_marker(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The worker writes a file → a background WATCH eval runs → ON-TRACK (no
        # steer). The WATCH defaults to ON-TRACK, so a clean turn would otherwise be
        # SILENT — and silence reads as "the mentor never watched". The handler must
        # surface a compact `review_ok` marker so the supervision is observably
        # closed (symmetric with the AUGMENT `checked` row).
        runner = _WriteThenSleepRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", watch="ON-TRACK"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # ON-TRACK → no steer re-drive (single worker turn) and exactly one marker.
        assert len(runner.turn_messages) == 1
        assert _mentor_notes(sender) == []
        assert len(_mentor_rows(sender, "review_ok")) == 1

    async def test_an_unreadable_watch_reply_is_named_beside_the_clean_verdict(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # AF-150. The WATCH eval answers past its own grammar and the turn-end FINAL
        # answers ON-TRACK. "No concerns" is then true of ONE eval and unknown for
        # the other, so the row must say so — an unreadable answer absorbed into an
        # approval is exactly the lie this item names.
        runner = _WriteThenSleepRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE",
                watch="The worker seems to be going the wrong way, it should stop",
                final="ON-TRACK",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(), work_dir=task_dir, send=sender, request_id="r1",
            runner_registry={}, mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        rows = _mentor_rows(sender, "review_ok")
        assert len(rows) == 1
        assert "no concerns" in rows[0]
        assert "could not read" in rows[0], rows[0]
        assert "1 further reply" in rows[0], rows[0]

    async def test_a_turn_whose_every_mentor_reply_is_unreadable_closes_unchecked(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Nothing the mentor said could be acted on. Before AF-150 this turn emitted
        # NO row at all, which renders identically to "the mentor never watched" —
        # a different fact with a different cause (wiring, not prompt). The reader
        # has to be able to tell them apart, so the turn is declared UNCHECKED.
        runner = _WriteThenSleepRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE",
                watch="I think this is probably fine",
                final="Nothing jumps out at me",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(), work_dir=task_dir, send=sender, request_id="r1",
            runner_registry={}, mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert _mentor_rows(sender, "review_ok") == []
        notes = _mentor_notes(sender)
        assert len(notes) == 1, notes
        assert "UNCHECKED" in notes[0], notes[0]
        assert "its own instructions ask for" in notes[0], notes[0]

    async def test_an_unread_augment_reply_says_the_turn_ran_unsupervised(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # AF-149. `task_mutates` is False for TWO different reasons — the mentor
        # said the task is read-only, or its reply carried no MUTATES marker and
        # the parser fell back to the cheaper path. That flag gates the whole
        # turn-boundary block, INCLUDING the UNCHECKED rows above, so the case that
        # most needs declaring is the one case the declaring code never runs for.
        #
        # The tolerance itself is deliberately unchanged: the turn still proceeds.
        # What changes is that it stops being silent about which False this was.
        runner = _WriteThenSleepRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="here are some notes, no marker"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(), work_dir=task_dir, send=sender, request_id="r1",
            runner_registry={}, mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        notes = _mentor_notes(sender)
        assert any("no MUTATES marker" in n for n in notes), notes
        assert any("unsupervised" in n for n in notes), notes

    async def test_a_mentor_that_really_said_read_only_is_not_called_unsupervised(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The control, and the case above cannot discriminate without it: both
        # turns reach the turn boundary with `task_mutates` False, and only the
        # REASON differs. Without this arm a version that emits the notice on every
        # read-only turn passes — and would then label every genuine Q&A turn
        # unsupervised, which is the false alarm this item warned about.
        runner = _WriteThenSleepRunner()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: no\nNONE"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(), work_dir=task_dir, send=sender, request_id="r1",
            runner_registry={}, mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        notes = _mentor_notes(sender)
        assert not any("unsupervised" in n for n in notes), notes

    async def test_mutating_turn_without_writes_is_still_reviewed(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A mutating turn whose worker wrote NOTHING triggers no per-write WATCH eval,
        # but the TURN-END `final_review` judges the outcome regardless — so the mentor
        # now genuinely reviews the turn and (ON-TRACK) closes it with `review_ok`.
        # Previously this turn closed in silence (the gap the user flagged).
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE", watch="ON-TRACK", final="ON-TRACK",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert len(_mentor_rows(sender, "review_ok")) == 1

    async def test_final_review_steers_a_done_that_punts_verification(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The core fix: a turn that ends by declaring done / handing a required
        # verification to the user — with NO file-write, so the per-write WATCH never
        # judged the concluding prose — is caught by `final_review` and bounced back to
        # the worker as a steer message (and NO false "reviewed — no concerns").
        correction = "verify it yourself through the project containers before done"
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE", watch="ON-TRACK",
                final=f"STEER: {correction}",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # The handoff was caught and the worker was re-driven with the correction.
        assert len(runner.turn_messages) >= 2
        assert correction in _mentor_notes(sender)
        # A steer spoke → no false clean-review marker.
        assert _mentor_rows(sender, "review_ok") == []

    async def test_a_steer_that_gets_satisfied_says_so(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The most informative outcome there is, and it used to be invisible.

        Observed 2026-07-29 (task 49e6e3b2): the mentor rejected a "done" resting on
        unit tests, the worker went and did the container rebuild plus the browser
        check, the mentor's next verdict was ON-TRACK — and the reader saw only the
        rejection, because the clean-review marker fired solely when the mentor had
        never steered. The loop visibly opened and never visibly closed, which is
        precisely what makes a user stop trusting the supervision.
        """
        correction = "rebuild the ui container and verify it in the browser"
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        finals = iter([f"STEER: {correction}", "ON-TRACK", "ON-TRACK"])

        def _build(**_kw: Any) -> Any:  # noqa: ANN401
            async def _ask(session_id: str, message: str) -> tuple[str, str]:
                await asyncio.sleep(0)
                if "JOB: AUGMENT" in message:
                    reply = "MUTATES: yes\nNONE"
                elif "JOB: FINAL" in message:
                    reply = next(finals, "ON-TRACK")
                else:
                    reply = "ON-TRACK"
                return reply, session_id or "mentor-session"
            return _ask

        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask", _build,
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # The correction was delivered…
        assert correction in _mentor_notes(sender)
        # …and the fact that it was ACCEPTED is stated, not left to inference.
        rows = _mentor_rows(sender, "review_ok")
        assert len(rows) == 1
        assert "steered 1x" in rows[0]
        assert "no further concerns" in rows[0]

    async def test_running_out_of_steers_is_not_reported_as_approval(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A turn that ends with the mentor still objecting must not end in silence.

        Silence is how the reader has learned to read "reviewed, fine" — so the one
        case where the concerns are genuinely unresolved is the one case that must
        never be quiet about it.
        """
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE", watch="ON-TRACK",
                final="STEER: do it properly",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # Never claimed as clean…
        assert _mentor_rows(sender, "review_ok") == []
        # …and the state is spelled out precisely: at the cap the last correction
        # WAS delivered, and what never happened is the re-check. Observed
        # 2026-07-31 — the first version announced "concerns remain" and dropped the
        # concern, recording only that the mentor had wanted something.
        closing = [n for n in _mentor_notes(sender) if "never verified" in n]
        assert closing
        # Which instruction went unverified — "concerns remain" alone records only
        # that the mentor wanted something, not what.
        assert "do it properly" in closing[-1]

    async def test_mentor_session_persists_across_turns(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The per-task holder builds the mentor session ONCE and reuses it — so the
        # mentor conversation (memory) spans the task's turns.
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: no\nNONE"),
        )
        holder = MentorSupervisorHolder()
        for _ in range(2):
            await run_prompt(
                _make_request(),
                work_dir=task_dir,
                send=_Sender(),
                request_id="r1",
                runner_registry={},
                mentor_holder=holder,
                settings_factory=_settings_factory,
                runner_builder=_build_runner_factory(
                    _RecordingRunner(events=list(_CLEAN_EVENTS)),
                ),
            )
        assert holder.mentor_session is not None
        # Resume id captured on the first turn, carried forward (memory).
        assert holder.mentor_session.session_id == "mentor-sess-1"


@pytest.mark.asyncio
class TestProjectQualityGate:
    """The turn-end gate runs the PROJECT'S OWN check and hands FINAL an exit code.

    The failure it closes (2026-07-27): a worker declared done with a react-refresh
    regression and reported lint `exit 0`, because the rule was `warn` behind a
    command that ignored warnings. Asking the model whether it ran the check is not
    verification — the agent runs it.
    """

    @staticmethod
    def _patch_gate(monkeypatch: pytest.MonkeyPatch, calls: list[str], exit_code: int = 0):  # noqa: ANN205
        async def _fake(request, *, work_dir):  # noqa: ANN001, ANN202, ARG001
            calls.append(request.command)
            from ai_council_proto.ai_council.agent.v1 import RunPreCommitCheckResponse
            from council_agent.handlers.run_precommit_check import PreCommitCheckOutcome
            return PreCommitCheckOutcome(
                RunPreCommitCheckResponse(exit_code=exit_code, output="boom\nline2"),
            )
        monkeypatch.setattr(
            "council_agent.turn.supervision.run_precommit_check_handler", _fake,
        )

    async def _run(self, task_dir: Path, runner, **req: object) -> None:  # noqa: ANN001
        await run_prompt(
            _make_request(**req),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )

    async def test_runs_on_a_code_changing_turn(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[str] = []
        self._patch_gate(monkeypatch, calls)
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", watch="ON-TRACK"),
        )
        await self._run(
            task_dir, _WriteThenSleepRunner(), precommit_command="pnpm lint",
        )
        assert calls == ["pnpm lint"]

    async def test_skipped_when_the_turn_changed_no_code(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A lint/test suite after pure Q&A costs minutes and proves nothing."""
        calls: list[str] = []
        self._patch_gate(monkeypatch, calls)
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", final="ON-TRACK"),
        )
        await self._run(
            task_dir,
            _RecordingRunner(events=list(_CLEAN_EVENTS)),
            precommit_command="pnpm lint",
        )
        assert calls == []

    async def test_skipped_when_no_command_is_configured(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Guessing a command per ecosystem would be the hand-maintained registry
        this project forbids — no config means no gate."""
        calls: list[str] = []
        self._patch_gate(monkeypatch, calls)
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", watch="ON-TRACK"),
        )
        await self._run(task_dir, _WriteThenSleepRunner())
        assert calls == []

    async def test_a_raising_gate_never_wedges_the_turn(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _boom(request, *, work_dir):  # noqa: ANN001, ANN202, ARG001
            msg = "gate exploded"
            raise RuntimeError(msg)

        monkeypatch.setattr(
            "council_agent.turn.supervision.run_precommit_check_handler", _boom,
        )
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: yes\nNONE", watch="ON-TRACK"),
        )
        # Completes normally — the turn is not held hostage by its own gate.
        await self._run(
            task_dir, _WriteThenSleepRunner(), precommit_command="pnpm lint",
        )


class TestCodeReviewReachesTheWorker:
    """The reviewer is useless if its findings never leave the mentor.

    The point is that a finding becomes a correction the worker must answer, on the
    same loop that already delivers convention steers.
    """

    @staticmethod
    def _git_stand(work_dir: Path) -> Path:
        """A real repo with a NEW, untracked file — where the logic usually is.

        Untracked matters: measured 2026-07-30, the helper carrying the defect this
        review exists to catch was a brand-new file, invisible to a plain `git diff`.
        """
        stand = work_dir / "task-task-123"
        subprocess.run(["git", "init", "-q", str(stand)], check=True)
        subprocess.run(
            ["git", "-C", str(stand), "config", "user.email", "t@t"], check=True,
        )
        subprocess.run(
            ["git", "-C", str(stand), "config", "user.name", "t"], check=True,
        )
        (stand / "seed.txt").write_text("seed\n")
        subprocess.run(["git", "-C", str(stand), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(stand), "commit", "-qm", "init"], check=True,
        )
        (stand / "suggest.ts").write_text("export const slug = (s) => s\n")
        return stand

    async def test_a_review_finding_is_delivered_as_a_steer(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._git_stand(task_dir)
        finding = "`Добавить OAuth login` -> `feat/oauth-login`: the verb is dropped"
        seen: list[str] = []

        def _build(**_kw: Any) -> Any:  # noqa: ANN401
            async def _ask(session_id: str, message: str) -> tuple[str, str]:
                await asyncio.sleep(0)
                seen.append(message)
                if "JOB: AUGMENT" in message:
                    return "MUTATES: yes\nNONE", session_id or "s1"
                if "JOB: REVIEW" in message:
                    return f"STEER: {finding}", session_id or "s1"
                return "ON-TRACK", session_id or "s1"
            return _ask

        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask", _build,
        )
        runner = _WriteThenSleepRunner()
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        # The reviewer was handed the ACTUAL code, new file included.
        review = next((m for m in seen if "JOB: REVIEW" in m), "")
        assert "suggest.ts" in review
        assert "export const slug" in review
        # …and its finding reached the worker as a correction, with the case intact.
        assert any(finding in n for n in _mentor_notes(sender))
        assert len(runner.turn_messages) >= 2

    async def test_a_pure_qa_turn_is_never_reviewed(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No code changed → no diff → asking a reviewer to judge one is a wasted
        call and an invitation to invent a defect."""
        seen: list[str] = []

        def _build(**_kw: Any) -> Any:  # noqa: ANN401
            async def _ask(session_id: str, message: str) -> tuple[str, str]:
                await asyncio.sleep(0)
                seen.append(message)
                if "JOB: AUGMENT" in message:
                    return "MUTATES: no\nNONE", session_id or "s1"
                return "ON-TRACK", session_id or "s1"
            return _ask

        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask", _build,
        )
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=_Sender(),
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(
                _RecordingRunner(events=list(_CLEAN_EVENTS)),
            ),
        )
        assert not any("JOB: REVIEW" in m for m in seen)


class TestTheReviewStopsOnEvidenceNotOnACount:
    """A fixed cap answers "how many corrections?" when the question is "is this
    still going anywhere?" — and those come apart in both directions.

    Observed 2026-07-31 (task ef600040): a turn where every round landed a real fix
    was cut off at three with its last correction unverified, and went back to the
    human unfinished. The opposite failure is a turn spending three full worker
    turns on the same objection.
    """

    async def test_a_converging_review_is_allowed_to_finish(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Different concern each round = a supervisor working through a list. The
        old cap of three would have cut this off mid-review."""
        finals = iter([
            "STEER: first concern",
            "STEER: second, unrelated concern",
            "STEER: third, also unrelated",
            "STEER: fourth, still new",
            "ON-TRACK",
        ])

        def _build(**_kw: Any) -> Any:  # noqa: ANN401
            async def _ask(session_id: str, message: str) -> tuple[str, str]:
                await asyncio.sleep(0)
                if "JOB: AUGMENT" in message:
                    return "MUTATES: yes\nNONE", session_id or "s1"
                if "JOB: FINAL" in message:
                    return next(finals, "ON-TRACK"), session_id or "s1"
                return "ON-TRACK", session_id or "s1"
            return _ask

        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask", _build,
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(
                _RecordingRunner(events=list(_CLEAN_EVENTS)),
            ),
        )
        # Four rounds delivered — past the old ceiling — and closed by agreement.
        assert len(_mentor_notes(sender)) == 4
        rows = _mentor_rows(sender, "review_ok")
        assert len(rows) == 1
        assert "steered 4x" in rows[0]

    async def test_a_repeated_correction_ends_the_exchange(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The mentor restating its point means the last round did not land; another
        identical exchange costs a worker turn and changes nothing."""
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(
                augment="MUTATES: yes\nNONE", watch="ON-TRACK",
                final="STEER: verify it through the project containers",
            ),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(
                _RecordingRunner(events=list(_CLEAN_EVENTS)),
            ),
        )
        # Delivered once, then recognised as a repeat — not three times.
        assert len(_mentor_notes(sender)) == 2  # the steer + the closing note
        closing = _mentor_notes(sender)[-1]
        assert "restating the same point" in closing
        assert "verify it through the project containers" in closing

    def test_a_rephrased_repeat_still_counts_as_one(self) -> None:
        """A supervisor restating an unmet objection rewords it; equality would miss
        every real repeat."""
        from council_agent.turn.supervision import _is_repeat_steer

        assert _is_repeat_steer(
            "Verify it through the project containers before declaring done",
            "verify it through the project containers before declaring done.",
        )
        assert not _is_repeat_steer(
            "Verify it through the project containers",
            "Stop spawning subagents — this project requires solo execution",
        )
        # Nothing to compare against on the first round.
        assert not _is_repeat_steer("anything", "")


@pytest.mark.asyncio
class TestFinalGateFailureIsVisible:
    """A supervision loop that opens and never visibly closes destroys trust.

    Observed 2026-08-01 (task 6422e11a): FINAL died with `403 Request not allowed`
    after 304s. The turn had skipped its mandatory browser check — FINAL is exactly
    what would have caught that — and the reader saw nothing at all.

    The old code returned silently on any FINAL exception. Silence is defensible
    toward the WORKER (it is done; wedging it helps nobody) and indefensible toward
    the reader, for whom "no closing message" is how an APPROVED turn also looks.
    """

    async def test_a_dead_final_gate_says_so(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import council_agent.mentor_supervisor as ms

        monkeypatch.setattr(ms, "_FINAL_RETRY_DELAY_S", 0.0)
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _session_ask_builder_final_dies(),
        )
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )

        notes = _mentor_notes(sender)
        assert notes, "the closing gate died and the reader was told nothing"
        assert any("403" in n for n in notes), (
            "the reason must be named — 'something went wrong' cannot be acted on"
        )
        assert any("UNCHECKED" in n for n in notes)
        # And it must NOT also claim an approval it never got.
        assert _mentor_rows(sender, "review_ok") == []

    async def test_a_healthy_final_gate_still_approves(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Guards the guard: a failure path that fires on healthy turns would make
        every turn read as unchecked."""
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(),
        )
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        assert len(_mentor_rows(sender, "review_ok")) == 1
        assert not any("UNCHECKED" in n for n in _mentor_notes(sender))


def _timeline(sender: _Sender) -> list[str]:
    """Every streamed event, with a mentor row named by its variant."""
    out: list[str] = []
    for m in sender.sent:
        ev = m.prompt_event
        if ev is None:
            continue
        name, value = betterproto.which_one_of(ev, "payload")
        mentor = value if isinstance(value, MentorMessageEvent) else None
        out.append(f"mentor:{mentor.variant}" if mentor is not None else name)
    return out


@pytest.mark.asyncio
class TestMentorPhasesAreAnnounced:
    """Whoever is working is named on the stream before the work starts.

    While the mentor reads the project before the worker starts, and while it
    reviews the finished turn, the worker is idle and nothing else is streamed.
    Task 6a5c67d4 (2026-11-16) sat 2 min 10 s on "Queued — waiting to start"
    between the person's message and the mentor's guidance.
    """

    async def _run(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
        runner: _RecordingRunner, **mentor: str,
    ) -> _Sender:
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(**mentor),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=MentorSupervisorHolder(),
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(runner),
        )
        return sender

    async def test_the_mentor_announces_its_reading_before_anything_else(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sender = await self._run(
            task_dir, monkeypatch, _RecordingRunner(events=list(_CLEAN_EVENTS)),
            augment="MUTATES: no\nNONE",
        )
        timeline = _timeline(sender)
        assert timeline[0] == "mentor:preparing"
        assert timeline.index("mentor:checked") > 0

    async def test_a_reviewed_turn_announces_the_review_after_the_worker_stops(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sender = await self._run(
            task_dir, monkeypatch, _WriteThenSleepRunner(),
            augment="MUTATES: yes\nNONE", watch="ON-TRACK",
        )
        timeline = _timeline(sender)
        reviewing = timeline.index("mentor:reviewing")
        assert "tool_start" in timeline[:reviewing], "the worker's work comes first"
        assert reviewing < timeline.index("mentor:review_ok")

    async def test_every_round_of_a_steered_review_is_announced(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # review → steer → the worker works again → review again: each review is
        # a separate wait, and the second one would otherwise read as the worker.
        sender = await self._run(
            task_dir, monkeypatch, _WriteThenSleepRunner(),
            augment="MUTATES: yes\nNONE", watch="STEER: fix it properly",
            final="ON-TRACK",
        )
        timeline = _timeline(sender)
        steer = timeline.index("mentor:note")
        assert "mentor:reviewing" in timeline[:steer]
        assert "mentor:reviewing" in timeline[steer:]

    async def test_a_turn_with_no_review_announces_none(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Control: a read-only turn has no turn-end review, so it must not claim one.
        sender = await self._run(
            task_dir, monkeypatch, _RecordingRunner(events=list(_CLEAN_EVENTS)),
            augment="MUTATES: no\nNONE",
        )
        assert "mentor:reviewing" not in _timeline(sender)

    async def test_the_guidance_row_carries_the_guidance_not_the_request_again(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The person's message sits right above this row; repeating it made the
        # first screen of every task its own echo. The worker still gets both.
        runner = _RecordingRunner(events=list(_CLEAN_EVENTS))
        sender = await self._run(
            task_dir, monkeypatch, runner,
            augment="MUTATES: no\n- use the grpc helper",
        )
        assert _mentor_rows(sender, "improved") == ["- use the grpc helper"]
        brief = runner.turn_messages[0] or ""
        assert brief.startswith("hello") and "use the grpc helper" in brief

    async def test_the_plan_review_is_announced_on_this_turn_s_stream(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The plan triage is called by the control protocol, outside run_prompt;
        # what it announces must still land on the turn that is waiting on it.
        holder = MentorSupervisorHolder()
        monkeypatch.setattr(
            "council_agent.turn.supervision.build_mentor_session_ask",
            _fake_session_ask_builder(augment="MUTATES: no\nNONE"),
        )
        sender = _Sender()
        await run_prompt(
            _make_request(),
            work_dir=task_dir,
            send=sender,
            request_id="r1",
            runner_registry={},
            mentor_holder=holder,
            settings_factory=_settings_factory,
            runner_builder=_build_runner_factory(_RecordingRunner(events=list(_CLEAN_EVENTS))),
        )
        assert holder.announce is not None
        await holder.announce("triaging", "Mentor is reviewing the worker's plan.")
        assert _timeline(sender)[-1] == "mentor:triaging"
        last = sender.sent[-1].prompt_event
        assert last is not None and last.request_id == "r1"
