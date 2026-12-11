"""Unit tests for answer_permission/answer_question/cancel_turn handlers (P6.5, T6.10.b)."""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AnswerPermissionRequest,
    AnswerQuestionRequest,
    CancelTurnRequest,
)
from council_agent.handlers.answer_permission import answer_permission
from council_agent.handlers.answer_question import answer_question
from council_agent.handlers.cancel_turn import cancel_turn
from council_agent.turn.context import RunnerRegistry


class _SpyRunner:
    """Runner-protocol stub that records all method calls."""

    def __init__(
        self,
        *,
        permission_raises: Exception | None = None,
        question_raises: Exception | None = None,
        cancel_raises: Exception | None = None,
    ) -> None:
        self.permission_calls: list[tuple[str, str]] = []
        self.question_calls: list[tuple[str, str]] = []
        # Whether a pending question actually existed to resolve.
        self.question_heard = True
        self.cancel_calls = 0
        self._perm_raises = permission_raises
        self._q_raises = question_raises
        self._cancel_raises = cancel_raises

    async def run_turn(  # type: ignore[no-untyped-def]
        self, **kwargs: Any,  # noqa: ARG002, ANN401
    ):
        return
        yield  # type: ignore[unreachable]

    async def interject(self, content: str) -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None:
        if self._cancel_raises is not None:
            raise self._cancel_raises
        self.cancel_calls += 1

    async def answer_permission(self, request_id: str, decision: str) -> None:
        if self._perm_raises is not None:
            raise self._perm_raises
        self.permission_calls.append((request_id, decision))

    async def answer_question(self, question_id: str, answer: str) -> bool:
        if self._q_raises is not None:
            raise self._q_raises
        self.question_calls.append((question_id, answer))
        return self.question_heard


@pytest.mark.asyncio
class TestAnswerPermission:
    async def test_delivers_to_active_runner(self) -> None:
        runner = _SpyRunner()
        registry: RunnerRegistry = {"prompt-1": runner}  # type: ignore[dict-item]

        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="prompt-1",
                request_id="perm-42",
                decision="allow",
            ),
            runner_registry=registry,
        )
        assert outcome.error == ""
        assert outcome.response.delivered is True
        assert runner.permission_calls == [("perm-42", "allow")]

    async def test_missing_runner_returns_delivered_false(self) -> None:
        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="prompt-stale",
                request_id="perm-1",
                decision="deny",
            ),
            runner_registry={},
        )
        assert outcome.error == ""
        assert outcome.response.delivered is False

    async def test_missing_prompt_id_rejected(self) -> None:
        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="",
                request_id="perm-1",
                decision="allow",
            ),
            runner_registry={},
        )
        assert "prompt_request_id" in outcome.error

    async def test_missing_request_id_rejected(self) -> None:
        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="p",
                request_id="",
                decision="allow",
            ),
            runner_registry={},
        )
        assert "request_id is required" in outcome.error

    async def test_invalid_decision_rejected(self) -> None:
        runner = _SpyRunner()
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="p1",
                request_id="r1",
                decision="maybe",
            ),
            runner_registry=registry,
        )
        assert "invalid decision" in outcome.error.lower()
        # Runner not called.
        assert runner.permission_calls == []

    async def test_runner_notimplemented_surfaced(self) -> None:
        runner = _SpyRunner(
            permission_raises=NotImplementedError("T7.2.f not wired yet"),
        )
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="p1",
                request_id="r1",
                decision="allow",
            ),
            runner_registry=registry,
        )
        assert "does not implement answer_permission" in outcome.error
        assert outcome.response.delivered is False

    async def test_runner_runtime_error_surfaced(self) -> None:
        runner = _SpyRunner(
            permission_raises=RuntimeError("boom"),
        )
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await answer_permission(
            AnswerPermissionRequest(
                prompt_request_id="p1",
                request_id="r1",
                decision="allow",
            ),
            runner_registry=registry,
        )
        assert "RuntimeError" in outcome.error
        assert "boom" in outcome.error


@pytest.mark.asyncio
class TestAnswerQuestion:
    async def test_delivers_to_active_runner(self) -> None:
        runner = _SpyRunner()
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await answer_question(
            AnswerQuestionRequest(
                prompt_request_id="p1",
                question_id="q1",
                answer="user reply",
            ),
            runner_registry=registry,
        )
        assert outcome.error == ""
        assert outcome.response.delivered is True
        assert runner.question_calls == [("q1", "user reply")]

    async def test_empty_answer_accepted(self) -> None:
        runner = _SpyRunner()
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await answer_question(
            AnswerQuestionRequest(
                prompt_request_id="p1",
                question_id="q1",
                answer="",
            ),
            runner_registry=registry,
        )
        assert outcome.error == ""
        assert outcome.response.delivered is True
        # Empty answer forwarded verbatim — protocol contract.
        assert runner.question_calls == [("q1", "")]

    async def test_missing_runner_returns_delivered_false(self) -> None:
        outcome = await answer_question(
            AnswerQuestionRequest(
                prompt_request_id="stale",
                question_id="q",
                answer="a",
            ),
            runner_registry={},
        )
        assert outcome.error == ""
        assert outcome.response.delivered is False


@pytest.mark.asyncio
class TestCancelTurn:
    async def test_cancels_active_runner(self) -> None:
        runner = _SpyRunner()
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await cancel_turn(
            CancelTurnRequest(prompt_request_id="p1"),
            runner_registry=registry,
        )
        assert outcome.error == ""
        assert outcome.response.was_running is True
        assert runner.cancel_calls == 1

    async def test_missing_runner_returns_was_running_false(self) -> None:
        outcome = await cancel_turn(
            CancelTurnRequest(prompt_request_id="stale"),
            runner_registry={},
        )
        assert outcome.error == ""
        assert outcome.response.was_running is False

    async def test_missing_prompt_id_rejected(self) -> None:
        outcome = await cancel_turn(
            CancelTurnRequest(prompt_request_id=""),
            runner_registry={},
        )
        assert "prompt_request_id is required" in outcome.error

    async def test_runner_cancel_error_surfaced(self) -> None:
        runner = _SpyRunner(cancel_raises=RuntimeError("subprocess kill failed"))
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]
        outcome = await cancel_turn(
            CancelTurnRequest(prompt_request_id="p1"),
            runner_registry=registry,
        )
        assert "subprocess kill failed" in outcome.error
        assert outcome.response.was_running is False


@pytest.mark.asyncio
class TestAnAnswerNobodyWasWaitingFor:
    """A registered runner is not proof that the QUESTION still exists.

    Its card can have been superseded (a fresh sign-in card after a refused
    code) or its login process can have died while the turn ran on. Reporting
    delivery there leaves the card saying "checking…" for a verdict nobody will
    ever produce — the person did their part and the words went nowhere. The
    gateway turns a False into a 409 that says to send the message again, which
    is the one case where they must.
    """

    async def test_a_resolved_question_reports_delivered(self) -> None:
        runner = _SpyRunner()
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]

        outcome = await answer_question(
            AnswerQuestionRequest(
                prompt_request_id="p1", question_id="q1", answer="abc#def",
            ),
            runner_registry=registry,
        )

        assert outcome.error == ""
        assert outcome.response.delivered is True

    async def test_a_question_nobody_holds_reports_not_delivered(self) -> None:
        runner = _SpyRunner()
        runner.question_heard = False  # the router had no pending future
        registry: RunnerRegistry = {"p1": runner}  # type: ignore[dict-item]

        outcome = await answer_question(
            AnswerQuestionRequest(
                prompt_request_id="p1", question_id="stale", answer="abc#def",
            ),
            runner_registry=registry,
        )

        assert outcome.error == ""
        assert outcome.response.delivered is False, (
            "a live runner is not proof the question is still awaited"
        )
