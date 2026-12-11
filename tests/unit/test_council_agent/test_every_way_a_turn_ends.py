"""Every way a workspace turn ends, observed from outside ``run_prompt``.

The handler has a dozen exits, and each owes the caller something different: a
refused request owes an error and nothing on the stream; a turn that ran owes
EXACTLY one terminal frame (ADR-043 I3); a deferred turn owes no terminal at all,
because Council runs it later under the same id. Every exit also owes the
per-task ledgers their cleanup — a leaked registry entry refuses the next
dispatch of the same id as a redelivery.

These tests read only what crosses the boundary: what ``send`` received, the
returned outcome, and the ledgers the dispatcher hands in. Nothing here names a
private function of the handler, so the tests hold whatever shape the handler
takes inside (RF-4: ``knowledge/decision/f499df896b464f88ba1e8469dd08d506``).

The mentor's model call and the project's quality gate are replaced wherever a
``council_agent`` module holds the real object (``_replace_everywhere``), rather
than at one module path: a patch at a path the code no longer reads from is
silent, and the test then talks to a real ``claude``.
"""
from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import betterproto
import pytest
from ai_council_proto.ai_council.agent.v1 import AgentMessage, RunPromptRequest
from claude_bridge.claude_code_runner import _describe_result_error
from council_agent.handlers import run_precommit_check as precommit_module
from council_agent.handlers.run_prompt import run_prompt
from council_agent.mentor_supervisor import (
    MentorSupervisorHolder,
    build_mentor_session_ask,
)
from council_agent.runner_factory import UnknownProviderError
from council_agent.turn.context import HeldDirective

_CLEAN_LEG: list[dict[str, Any]] = [
    {"type": "session_started", "session_id": "sess-1", "model": "m"},
    {"type": "text_delta", "text": "done"},
    {
        "type": "turn_complete", "session_id": "sess-1", "duration_ms": 5,
        "usage": {"reported": True, "models": [{"model": "m", "output_tokens": 3}]},
    },
]


def _leg(session: str, text: str) -> list[dict[str, Any]]:
    return [
        {"type": "session_started", "session_id": session, "model": "m"},
        {"type": "text_delta", "text": text},
        {"type": "turn_complete", "session_id": session, "duration_ms": 5},
    ]


class _Worker:
    """The worker's runner. Leg ``n`` yields ``legs[n]`` (the last one repeats).

    An item of a leg that is an exception is raised at that point of the stream,
    the way a runner dies mid-turn.
    """

    def __init__(
        self,
        legs: list[list[Any]] | None = None,
        *,
        raises: BaseException | None = None,
        cancel_raises: bool = False,
        stderr: str = "",
        log: list[tuple[str, str]] | None = None,
    ) -> None:
        self.legs = legs if legs is not None else [_CLEAN_LEG]
        self.raises = raises
        self.cancel_raises = cancel_raises
        self.last_stderr = stderr
        self.messages: list[str] = []
        self.sessions: list[str | None] = []
        self.modes: list[str] = []
        self.cancels = 0
        self.log = log
        self.on_leg: Callable[[], None] | None = None

    async def run_turn(self, **kwargs: Any) -> AsyncIterator[Any]:  # noqa: ANN401
        message = str(kwargs.get("message"))
        self.messages.append(message)
        self.sessions.append(kwargs.get("session_id"))
        self.modes.append(str(kwargs.get("permission_mode_override", "")))
        if self.log is not None:
            self.log.append(("worker", message))
        if self.on_leg is not None:
            self.on_leg()
        if self.raises is not None:
            raise self.raises
        for item in self.legs[min(len(self.messages), len(self.legs)) - 1]:
            if isinstance(item, BaseException):
                raise item
            yield item

    async def cancel(self) -> None:
        self.cancels += 1
        if self.cancel_raises:
            msg = "the subprocess is already gone"
            raise RuntimeError(msg)

    async def interject(self, content: str) -> bool:  # noqa: ARG002
        return False

    async def answer_permission(self, request_id: str, decision: str) -> None:
        """Runner-protocol member; no turn here asks for permission."""

    async def answer_question(self, question_id: str, answer: str) -> None:
        """Runner-protocol member; no turn here asks a question."""


class _Sender:
    """Captures what reached the stream; ``fail_on`` names payloads whose send raises."""

    def __init__(self, *, fail_on: tuple[str, ...] = ()) -> None:
        self.sent: list[AgentMessage] = []
        self.fail_on = fail_on
        self.on_mentor: Callable[[str], None] | None = None

    async def __call__(self, msg: AgentMessage) -> None:
        name, value = _payload(msg)
        if name in self.fail_on:
            text = f"stream closed while sending {name}"
            raise ConnectionResetError(text)
        self.sent.append(msg)
        if name == "mentor_message" and self.on_mentor is not None:
            self.on_mentor(value.variant)

    def kinds(self) -> list[str]:
        return [_payload(m)[0] for m in self.sent]

    def terminals(self) -> list[str]:
        return [k for k in self.kinds() if k in ("turn_complete", "error")]

    def payloads(self, kind: str) -> list[Any]:
        return [value for name, value in map(_payload, self.sent) if name == kind]


def _payload(msg: AgentMessage) -> tuple[str, Any]:
    """Every frame ``run_prompt`` sends is a prompt event."""
    assert msg.prompt_event is not None, f"not a prompt event: {msg}"
    return betterproto.which_one_of(msg.prompt_event, "payload")


@dataclass
class _Ledgers:
    """The per-task state the dispatcher hands every turn."""

    registry: dict[str, Any] = field(default_factory=dict)
    held: dict[str, list[HeldDirective]] = field(default_factory=dict)
    legs_started: set[str] = field(default_factory=set)
    notices: set[str] = field(default_factory=set)


def _settings() -> Any:  # noqa: ANN401
    return SimpleNamespace(
        claude_model="c", codex_model="x", gemini_model="g",
    )


def _request(**overrides: Any) -> RunPromptRequest:  # noqa: ANN401
    base: dict[str, Any] = {
        "task_id": "task-123", "message": "hello", "provider": "claude-code",
    }
    base.update(overrides)
    return RunPromptRequest(**base)


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    (tmp_path / "task-task-123").mkdir()
    return tmp_path


async def _run(  # noqa: PLR0913 — one call site per shape of dispatcher wiring
    work_dir: Path,
    ledgers: _Ledgers,
    worker: _Worker | None = None,
    *,
    request: RunPromptRequest | None = None,
    sender: _Sender | None = None,
    holder: MentorSupervisorHolder | None = None,
    builder: Callable[..., Any] | None = None,
    persistent: bool = False,
    resetter: Callable[..., Any] | None = None,
) -> Any:  # noqa: ANN401
    worker = worker if worker is not None else _Worker()
    kwargs: dict[str, Any] = {}
    if persistent:
        kwargs["runner_provider"] = lambda **_kw: worker
        if resetter is not None:
            kwargs["runner_resetter"] = resetter
    else:
        kwargs["runner_builder"] = builder or (lambda **_kw: (worker, None))
    return await run_prompt(
        request or _request(),
        work_dir=work_dir,
        send=sender if sender is not None else _Sender(),
        request_id="r1",
        runner_registry=ledgers.registry,
        human_directives=ledgers.held,
        legs_started=ledgers.legs_started,
        deferral_notices=ledgers.notices,
        mentor_holder=holder,
        settings_factory=_settings,
        **kwargs,
    )


def _replace_everywhere(
    monkeypatch: pytest.MonkeyPatch, real: object, fake: object,
) -> list[str]:
    """Bind ``fake`` wherever a loaded ``council_agent`` module holds ``real``."""
    replaced = []
    for module_name, module in list(sys.modules.items()):
        if module is None or not module_name.startswith("council_agent"):
            continue
        for attr, value in list(vars(module).items()):
            if value is real:
                monkeypatch.setattr(module, attr, fake)
                replaced.append(f"{module_name}.{attr}")
    return replaced


@dataclass
class _Mentor:
    """The mentor's model, by job; ``fail`` raises on AUGMENT."""

    augment: str = "MUTATES: no\nNONE"
    final: str = "ON-TRACK"
    fail: BaseException | None = None
    log: list[tuple[str, str]] | None = None
    asked: list[str] = field(default_factory=list)

    def builder(self) -> Callable[..., Any]:
        def _build(**_kw: Any) -> Any:  # noqa: ANN401
            async def _ask(session_id: str, message: str) -> tuple[str, str]:
                await asyncio.sleep(0)
                job = next(
                    (j for j in ("AUGMENT", "WATCH", "TRIAGE", "REVIEW", "FINAL")
                     if f"JOB: {j}" in message),
                    "",
                )
                self.asked.append(message)
                if self.log is not None:
                    self.log.append(("mentor", job))
                if job == "AUGMENT":
                    if self.fail is not None:
                        raise self.fail
                    return self.augment, session_id or "mentor-1"
                if job == "FINAL":
                    return self.final, session_id or "mentor-1"
                if job == "REVIEW":
                    return "NO FINDINGS", session_id or "mentor-1"
                return "ON-TRACK", session_id or "mentor-1"
            return _ask
        return _build


def _with_mentor(monkeypatch: pytest.MonkeyPatch, mentor: _Mentor) -> None:
    replaced = _replace_everywhere(
        monkeypatch, build_mentor_session_ask, mentor.builder(),
    )
    readers = [r for r in replaced if not r.startswith("council_agent.mentor_supervisor.")]
    assert readers, "no module reads build_mentor_session_ask — the fake would be idle"


@pytest.mark.asyncio
class TestARefusedRequestEmitsNothing:
    """Nothing ran, so nothing is owed to the stream: the error rides the RPC."""

    @pytest.mark.parametrize(("override", "error"), [
        ({"task_id": ""}, "task_id is required"),
        ({"provider": ""}, "provider is required"),
        ({"message": ""}, "message is required"),
    ])
    async def test_a_request_missing_a_field(
        self, work_dir: Path, override: dict[str, str], error: str,
    ) -> None:
        ledgers, sender, worker = _Ledgers(), _Sender(), _Worker()

        outcome = await _run(
            work_dir, ledgers, worker, request=_request(**override), sender=sender,
        )

        assert outcome.error == error
        assert sender.sent == []
        assert ledgers.registry == {}
        assert worker.messages == []

    async def test_a_task_directory_that_leads_outside_the_work_dir(
        self, tmp_path: Path,
    ) -> None:
        work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
        work.mkdir()
        elsewhere.mkdir()
        (work / "task-task-123").symlink_to(elsewhere)
        sender = _Sender()

        outcome = await _run(work, _Ledgers(), sender=sender)

        assert "outside work_dir" in outcome.error
        assert sender.sent == []

    async def test_a_task_directory_that_does_not_exist(self, tmp_path: Path) -> None:
        sender = _Sender()

        outcome = await _run(tmp_path, _Ledgers(), sender=sender)

        assert outcome.error.startswith("task directory does not exist")
        assert sender.sent == []

    @pytest.mark.parametrize(("raised", "error"), [
        (UnknownProviderError("unknown provider 'nope'"), "unknown provider 'nope'"),
        (ValueError("bad model"), "runner construction failed: bad model"),
    ])
    async def test_a_runner_that_cannot_be_built(
        self, work_dir: Path, raised: Exception, error: str,
    ) -> None:
        def _builder(**_kw: Any) -> Any:  # noqa: ANN401
            raise raised
        ledgers, sender = _Ledgers(), _Sender()

        outcome = await _run(work_dir, ledgers, builder=_builder, sender=sender)

        assert outcome.error == error
        assert sender.sent == []
        assert ledgers.registry == {}

    async def test_a_redelivery_leaves_the_running_turn_alone(
        self, work_dir: Path,
    ) -> None:
        running = _Worker()
        ledgers, sender, worker = _Ledgers(registry={"r1": running}), _Sender(), _Worker()

        outcome = await _run(work_dir, ledgers, worker, sender=sender)

        assert outcome.error == "a turn is already in flight for request_id=r1"
        assert ledgers.registry == {"r1": running}, "the first turn keeps its runner"
        assert worker.messages == []
        assert sender.sent == []


class _SignInWorker(_Worker):
    """A claude runner whose credentials are dead; the sign-in never completes."""

    def __init__(self, card: list[dict[str, Any]]) -> None:
        super().__init__()
        self.card = card

    def needs_reauth(self) -> bool:
        return True

    async def drive_chat_reauth(self) -> AsyncIterator[dict[str, Any]]:
        for item in self.card:
            yield item


@pytest.mark.asyncio
class TestTheSignInGate:
    async def test_a_sign_in_open_elsewhere_defers_the_turn_without_a_terminal(
        self, work_dir: Path,
    ) -> None:
        """Council holds the prompt and runs it later under the same id: a
        terminal now would end a turn that has not happened."""
        waiting = {"type": "warning", "code": "reauth_in_progress", "message": "wait"}
        ledgers = _Ledgers(held={"r1": [HeldDirective("m-2", "and the docs")]})
        sender, worker = _Sender(), _SignInWorker([waiting])

        outcome = await _run(work_dir, ledgers, worker, sender=sender)

        assert outcome.error == ""
        assert outcome.response.deferred_reason == "sign_in_in_progress"
        assert sender.terminals() == []
        assert [w.code for w in sender.payloads("warning")] == ["reauth_in_progress"]
        assert [u.content for u in outcome.response.undelivered_messages] == [
            "and the docs",
        ]
        assert ledgers.registry == {}, "a leaked entry refuses the re-dispatch"
        assert "r1" not in ledgers.held
        assert "r1" not in ledgers.legs_started
        assert worker.messages == []

    async def test_the_waiting_notice_is_said_once_per_prompt(
        self, work_dir: Path,
    ) -> None:
        waiting = {"type": "warning", "code": "reauth_in_progress", "message": "wait"}
        ledgers = _Ledgers()
        await _run(work_dir, ledgers, _SignInWorker([waiting]))
        again = _Sender()

        outcome = await _run(work_dir, ledgers, _SignInWorker([waiting]), sender=again)

        assert outcome.response.deferred_reason == "sign_in_in_progress"
        assert again.sent == []
        assert ledgers.notices == {"r1"}

    async def test_a_sign_in_that_did_not_complete_ends_the_turn_once(
        self, work_dir: Path,
    ) -> None:
        card = {"type": "question_raised", "question_id": "q1", "question": "sign in"}
        ledgers = _Ledgers(held={"r1": [HeldDirective("m-2", "and the docs")]})
        sender, worker = _Sender(), _SignInWorker([card])

        outcome = await _run(work_dir, ledgers, worker, sender=sender)

        assert outcome.error == ""
        assert sender.kinds() == ["question_raised", "turn_complete"]
        assert [u.content for u in outcome.response.undelivered_messages] == [
            "and the docs",
        ]
        assert ledgers.registry == {}
        assert worker.messages == []


@pytest.mark.asyncio
class TestTheMentorCannotRun:
    """The mentor is a hard dependency: the worker never runs unsupervised."""

    async def test_after_every_attempt_the_turn_halts_with_one_error(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _with_mentor(monkeypatch, _Mentor(fail=RuntimeError("API Error: 500")))
        holder, ledgers, sender, worker = (
            MentorSupervisorHolder(), _Ledgers(), _Sender(), _Worker(),
        )

        outcome = await _run(work_dir, ledgers, worker, sender=sender, holder=holder)

        assert outcome.error.startswith("mentor unavailable after 3 attempts")
        assert sender.terminals() == ["error"]
        assert [e.code for e in sender.payloads("error")] == ["mentor_unavailable"]
        assert [m.variant for m in sender.payloads("mentor_message")] == [
            "preparing", "retry", "retry", "error",
        ]
        assert worker.messages == []
        assert worker.cancels == 1, "a per-RPC runner is cancelled"
        assert ledgers.registry == {}
        assert holder.supervisor is None

    async def test_a_revoked_credential_is_tried_once(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        revoked = RuntimeError(_describe_result_error({
            "type": "result", "subtype": "success", "is_error": True,
            "result": "Failed to authenticate. API Error: 401 "
                      "OAuth access token has been revoked.",
        }))
        mentor = _Mentor(fail=revoked)
        _with_mentor(monkeypatch, mentor)
        sender = _Sender()

        await _run(
            work_dir, _Ledgers(), sender=sender, holder=MentorSupervisorHolder(),
        )

        assert len(mentor.asked) == 1
        assert [e.code for e in sender.payloads("error")] == ["mentor_auth_unrecoverable"]
        assert sender.terminals() == ["error"]

    async def test_a_persistent_runner_survives_the_halt(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _with_mentor(monkeypatch, _Mentor(fail=RuntimeError("API Error: 500")))
        worker = _Worker()

        await _run(
            work_dir, _Ledgers(), worker, holder=MentorSupervisorHolder(),
            persistent=True,
        )

        assert worker.cancels == 0

    async def test_the_halt_hands_back_what_the_human_said_and_clears_its_ledgers(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No leg ran, so no leg took the words: they go home with the response,
        and the turn stops claiming a leg that would take the next ones."""
        _with_mentor(monkeypatch, _Mentor(fail=RuntimeError("API Error: 500")))
        ledgers = _Ledgers(
            held={"r1": [HeldDirective("m-2", "and the docs")]}, notices={"r1"},
        )

        outcome = await _run(
            work_dir, ledgers, holder=MentorSupervisorHolder(),
        )

        assert [u.content for u in outcome.response.undelivered_messages] == [
            "and the docs",
        ]
        assert "r1" not in ledgers.held
        assert ledgers.legs_started == set()
        assert ledgers.notices == set()

    async def test_a_closed_stream_does_not_stop_the_halt(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _with_mentor(monkeypatch, _Mentor(fail=RuntimeError("API Error: 500")))
        worker = _Worker(cancel_raises=True)
        ledgers, sender = _Ledgers(), _Sender(fail_on=("error",))

        outcome = await _run(
            work_dir, ledgers, worker, sender=sender, holder=MentorSupervisorHolder(),
        )

        assert outcome.error.startswith("mentor unavailable")
        assert ledgers.registry == {}


@pytest.mark.asyncio
class TestATurnThatRan:
    async def test_a_clean_turn_ends_once_and_last(self, work_dir: Path) -> None:
        ledgers = _Ledgers(notices={"r1"})
        sender, worker = _Sender(), _Worker()

        outcome = await _run(work_dir, ledgers, worker, sender=sender)

        assert outcome.error == ""
        assert sender.kinds() == ["session_started", "text_delta", "turn_complete"]
        assert outcome.response.session_id == "sess-1"
        assert outcome.response.final_text == "done"
        assert ledgers.registry == {}
        assert ledgers.legs_started == set()
        assert ledgers.notices == set(), "a turn that ran owes no future wait a notice"
        assert worker.cancels == 1

    async def test_a_persistent_runner_is_not_cancelled(self, work_dir: Path) -> None:
        worker = _Worker()

        await _run(work_dir, _Ledgers(), worker, persistent=True)

        assert worker.cancels == 0

    async def test_a_runner_that_yields_nothing_still_ends_the_turn(
        self, work_dir: Path,
    ) -> None:
        sender = _Sender()

        outcome = await _run(work_dir, _Ledgers(), _Worker([[]]), sender=sender)

        assert outcome.error == ""
        assert sender.kinds() == ["turn_complete"]

    async def test_an_error_from_the_runner_is_the_only_terminal(
        self, work_dir: Path,
    ) -> None:
        failed = {"type": "error", "code": "claude_error", "message": "API Error: 500"}
        sender = _Sender()

        outcome = await _run(
            work_dir, _Ledgers(),
            _Worker([[{"type": "session_started", "session_id": "s"}, failed]]),
            sender=sender,
        )

        assert outcome.error == ""
        assert sender.terminals() == ["error"]

    async def test_a_runner_that_raises_ends_the_turn_with_runner_failed(
        self, work_dir: Path,
    ) -> None:
        ledgers = _Ledgers(held={"r1": [HeldDirective("m-2", "and the docs")]})
        sender = _Sender()

        outcome = await _run(
            work_dir, ledgers, _Worker(raises=RuntimeError("pipe broke")), sender=sender,
        )

        assert outcome.error == "runner raised: RuntimeError: pipe broke"
        assert [e.code for e in sender.payloads("error")] == ["runner_failed"]
        assert sender.terminals() == ["error"]
        assert [u.content for u in outcome.response.undelivered_messages] == [
            "and the docs",
        ]
        assert ledgers.registry == {}
        assert ledgers.legs_started == set()

    async def test_when_the_error_cannot_be_sent_the_way_out_still_terminalizes(
        self, work_dir: Path,
    ) -> None:
        sender = _Sender(fail_on=("error",))

        outcome = await _run(
            work_dir, _Ledgers(), _Worker(raises=RuntimeError("pipe broke")),
            sender=sender,
        )

        assert outcome.error.startswith("runner raised")
        assert sender.terminals() == ["turn_complete"]

    async def test_a_cancelled_turn_still_terminalizes_on_the_way_out(
        self, work_dir: Path,
    ) -> None:
        """The runner's own terminal was held back; cancellation skips the normal
        emission, and the frame the turn promised must still go out."""
        ledgers, sender = _Ledgers(), _Sender()
        leg = [*_CLEAN_LEG, asyncio.CancelledError()]

        with pytest.raises(asyncio.CancelledError):
            await _run(work_dir, ledgers, _Worker([leg]), sender=sender)

        assert sender.terminals() == ["turn_complete"]
        assert sender.payloads("turn_complete")[0].session_id == "sess-1"
        assert ledgers.registry == {}
        assert ledgers.legs_started == set()

    async def test_a_terminal_that_cannot_be_sent_does_not_raise(
        self, work_dir: Path,
    ) -> None:
        sender = _Sender(fail_on=("turn_complete",))

        outcome = await _run(work_dir, _Ledgers(), sender=sender)

        assert outcome.error == ""
        assert sender.terminals() == []

    async def test_a_cancel_that_raises_does_not_fail_the_turn(
        self, work_dir: Path,
    ) -> None:
        outcome = await _run(work_dir, _Ledgers(), _Worker(cancel_raises=True))

        assert outcome.error == ""


@pytest.mark.asyncio
class TestTheHumanIsHeard:
    """Words held between legs reach the worker in the same turn, before the
    mentor's own judgement and whether or not the mentor supervises it."""

    async def test_an_unsupervised_turn_delivers_them_before_its_terminal(
        self, work_dir: Path,
    ) -> None:
        """Every turn holds its runner's terminal back, not only a supervised
        one: any turn can be re-driven by the person speaking into it. A
        read-only turn that forwarded its first leg's terminal put the answer to
        the interjection AFTER the row the UI reads as "done" (2026-08-05:
        turn_complete 16:19:54, the answer 16:20:00)."""
        ledgers = _Ledgers(held={"r1": [HeldDirective("m-2", "use the script")]})
        sender = _Sender()
        worker = _Worker([_CLEAN_LEG, _leg("sess-1", "heard you")])

        outcome = await _run(work_dir, ledgers, worker, sender=sender)

        assert worker.messages == ["hello", "use the script"]
        assert worker.sessions[1] == "sess-1"
        assert sender.terminals() == ["turn_complete"]
        assert sender.kinds()[-1] == "turn_complete", "the answer precedes the end"
        assert outcome.response.undelivered_messages == []
        assert "r1" not in ledgers.held

    async def test_a_turn_the_mentor_judged_read_only_still_delivers_them(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The steer loop is skipped for a read-only turn; the person's words
        are not a steer and must not be skipped with it. When the drain lived
        inside that loop, a read-only turn ended "still holding human messages
        held=1" (first live probe, 2026-08-05)."""
        _with_mentor(monkeypatch, _Mentor(augment="MUTATES: no\nNONE"))
        ledgers = _Ledgers(held={"r1": [HeldDirective("m-2", "use the script")]})
        worker = _Worker([_CLEAN_LEG, _leg("sess-1", "heard you")])

        outcome = await _run(
            work_dir, ledgers, worker, holder=MentorSupervisorHolder(),
        )

        assert worker.messages[-1] == "use the script"
        assert outcome.response.undelivered_messages == []

    async def test_words_said_during_review_go_ahead_of_the_review(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        log: list[tuple[str, str]] = []
        _with_mentor(monkeypatch, _Mentor(augment="MUTATES: yes\nNONE", log=log))
        ledgers, sender = _Ledgers(), _Sender()
        said: list[bool] = []

        def _speak_once(variant: str) -> None:
            if variant == "reviewing" and not said:
                said.append(True)
                ledgers.held.setdefault("r1", []).append(
                    HeldDirective("m-2", "stop, use the script"),
                )
        sender.on_mentor = _speak_once
        worker = _Worker([_CLEAN_LEG, _leg("sess-1", "switched")], log=log)

        await _run(
            work_dir, ledgers, worker, sender=sender, holder=MentorSupervisorHolder(),
        )

        assert worker.messages[1] == "stop, use the script"
        heard_at = log.index(("worker", "stop, use the script"))
        finals = [i for i, entry in enumerate(log) if entry == ("mentor", "FINAL")]
        assert finals, "the review still ran"
        assert all(i > heard_at for i in finals), "no review judged the turn first"
        assert sender.terminals() == ["turn_complete"]
        assert sender.kinds()[-1] == "turn_complete"


@pytest.mark.asyncio
class TestTheMentorLetsGo:
    """The holder lives as long as the task; its supervisor, only as long as the turn.
    One left attached keeps routing the next turn's permission and plan decisions to a
    finished turn's mentor."""

    async def test_a_supervised_turn_detaches_its_supervisor(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _with_mentor(monkeypatch, _Mentor(augment="MUTATES: yes\nNONE"))
        holder = MentorSupervisorHolder()

        await _run(work_dir, _Ledgers(), holder=holder)

        assert holder.supervisor is None
        assert holder.mentor_session is not None, "the mentor's memory spans the task"

    async def test_a_supervised_turn_that_failed_detaches_it_too(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _with_mentor(monkeypatch, _Mentor(augment="MUTATES: yes\nNONE"))
        holder = MentorSupervisorHolder()

        await _run(
            work_dir, _Ledgers(), _Worker(raises=RuntimeError("pipe broke")),
            holder=holder,
        )

        assert holder.supervisor is None


@pytest.mark.asyncio
class TestTheQualityGate:
    async def test_a_failing_gate_hands_the_mentor_only_the_tail(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mentor = _Mentor(augment="MUTATES: yes\nNONE")
        _with_mentor(monkeypatch, mentor)
        output = "\n".join(f"line-{i:02d}" for i in range(30))

        async def _gate(*_a: Any, **_kw: Any) -> Any:  # noqa: ANN401
            return SimpleNamespace(
                error="", response=SimpleNamespace(exit_code=1, output=output),
            )
        assert _replace_everywhere(monkeypatch, precommit_module.run_precommit_check, _gate)
        write = {
            "type": "tool_start", "tool_use_id": "t1", "tool": "Write",
            "input": {"file_path": "x.py", "content": "x = 1\n"},
        }
        worker = _Worker([[*_CLEAN_LEG[:2], write, _CLEAN_LEG[2]]])

        await _run(
            work_dir, _Ledgers(), worker, holder=MentorSupervisorHolder(),
            request=_request(precommit_command="make check"),
        )

        final = next(m for m in mentor.asked if "JOB: FINAL" in m)
        assert "line-29" in final
        assert "line-05" in final
        assert "line-04" not in final

    async def test_a_gate_that_cannot_run_does_not_stop_the_turn(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _with_mentor(monkeypatch, _Mentor(augment="MUTATES: yes\nNONE"))

        async def _gate(*_a: Any, **_kw: Any) -> Any:  # noqa: ANN401
            return SimpleNamespace(error="no such command", response=None)
        assert _replace_everywhere(monkeypatch, precommit_module.run_precommit_check, _gate)
        write = {"type": "tool_start", "tool_use_id": "t1", "tool": "Write", "input": {}}
        sender = _Sender()

        outcome = await _run(
            work_dir, _Ledgers(), _Worker([[*_CLEAN_LEG[:2], write, _CLEAN_LEG[2]]]),
            sender=sender, holder=MentorSupervisorHolder(),
            request=_request(precommit_command="make check"),
        )

        assert outcome.error == ""
        assert sender.terminals() == ["turn_complete"]


@pytest.mark.asyncio
class TestAFirstAttemptThatNeverStarted:
    async def test_a_stale_resume_retries_on_a_fresh_runner_with_the_brief(
        self, work_dir: Path,
    ) -> None:
        stale = _Worker([[]], stderr="No conversation found with session ID: gone")
        fresh = _Worker([_leg("sess-2", "back on track")])
        ledgers, sender = _Ledgers(), _Sender()
        seen_in_registry: list[Any] = []
        fresh.on_leg = lambda: seen_in_registry.append(ledgers.registry.get("r1"))

        async def _resetter(**_kw: Any) -> _Worker:  # noqa: ANN401
            return fresh

        outcome = await _run(
            work_dir, ledgers, stale, sender=sender, persistent=True,
            resetter=_resetter,
            request=_request(session_id="gone", session_recovery_brief="BRIEF"),
        )

        assert stale.sessions == ["gone"]
        assert fresh.sessions == [None]
        assert fresh.messages[0].startswith("BRIEF")
        assert fresh.messages[0].endswith("hello")
        assert seen_in_registry == [fresh], "Cancel/Answer reach the live runner"
        assert outcome.response.session_id == "sess-2"
        assert [w.code for w in sender.payloads("warning")] == [
            "session_recovered_from_transcript",
        ]
        assert sender.terminals() == ["turn_complete"]
        assert ledgers.registry == {}

    async def test_a_retried_turn_still_ends_once_and_last(self, work_dir: Path) -> None:
        """The retry runs on a fresh state; the turn it belongs to may still have legs
        to go — here the person's words — and must hold its terminal for them."""
        stale = _Worker([[]], stderr="No conversation found with session ID: gone")
        fresh = _Worker([_leg("sess-2", "back"), _leg("sess-2", "heard you")])
        ledgers = _Ledgers(held={"r1": [HeldDirective("m-2", "use the script")]})
        sender = _Sender()

        async def _resetter(**_kw: Any) -> _Worker:  # noqa: ANN401
            return fresh

        await _run(
            work_dir, ledgers, stale, sender=sender, persistent=True,
            resetter=_resetter, request=_request(session_id="gone"),
        )

        assert fresh.messages[-1] == "use the script"
        assert sender.terminals() == ["turn_complete"]
        assert sender.kinds()[-1] == "turn_complete"

    async def test_a_retried_mutating_task_still_plans_first(
        self, work_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The stale-resume retry used to drop to execute mode and skip the mentor's
        triage of the plan, letting the worker mutate on a plan nobody approved."""
        _with_mentor(monkeypatch, _Mentor(augment="MUTATES: yes\nNONE"))
        stale = _Worker([[]], stderr="No conversation found with session ID: gone")
        fresh = _Worker([_leg("sess-2", "planned")])

        async def _resetter(**_kw: Any) -> _Worker:  # noqa: ANN401
            return fresh

        await _run(
            work_dir, _Ledgers(), stale, holder=MentorSupervisorHolder(),
            persistent=True, resetter=_resetter, request=_request(session_id="gone"),
        )

        assert stale.modes == ["plan"]
        assert fresh.modes[0] == "plan"

    async def test_a_401_before_any_output_is_retried_out_of_sight(
        self, work_dir: Path,
    ) -> None:
        doomed = [
            {"type": "session_started", "session_id": "s0"},
            {"type": "warning", "code": "api_retry_401", "message": "retrying"},
            {"type": "error", "code": "claude_error", "message": "API Error: 401"},
        ]
        worker = _Worker([doomed, _leg("sess-1", "ok")])
        sender = _Sender()

        outcome = await _run(work_dir, _Ledgers(), worker, sender=sender)

        assert len(worker.messages) == 2
        assert sender.kinds() == ["session_started", "text_delta", "turn_complete"]
        assert outcome.response.session_id == "sess-1"

    async def test_a_401_after_output_is_not_retried(self, work_dir: Path) -> None:
        late = [
            {"type": "session_started", "session_id": "s0"},
            {"type": "text_delta", "text": "half"},
            {"type": "error", "code": "claude_error", "message": "API Error: 401"},
        ]
        worker = _Worker([late, _leg("sess-1", "never")])
        sender = _Sender()

        await _run(work_dir, _Ledgers(), worker, sender=sender)

        assert len(worker.messages) == 1
        assert sender.terminals() == ["error"]
