"""``AnswerQuestion`` op handler (P6.5, T6.10.b).

Routes a UI-side answer to a runner-emitted ``question_raised`` event
during a workspace ``RunPrompt`` turn.  Mirror of
:mod:`council_agent.handlers.answer_permission` minus the decision
vocabulary (the user's answer is free-form text, including empty).

Empty answer is a valid response per the wire contract (T6.7
``QuestionRaisedRow`` allows empty submission meaning "no additional
context") — the handler MUST NOT reject it.
"""
from __future__ import annotations

from dataclasses import dataclass

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AnswerQuestionRequest,
    AnswerQuestionResponse,
)

from council_agent.turn.context import RunnerRegistry

logger = structlog.get_logger(__name__)


@dataclass
class AnswerQuestionOutcome:
    response: AnswerQuestionResponse
    error: str = ""


def _make_outcome(error: str) -> AnswerQuestionOutcome:
    return AnswerQuestionOutcome(AnswerQuestionResponse(), error=error)


async def answer_question(
    request: AnswerQuestionRequest,
    *,
    runner_registry: RunnerRegistry,
) -> AnswerQuestionOutcome:
    """Deliver a UI answer to the in-flight runner."""
    if not request.prompt_request_id:
        return _make_outcome("prompt_request_id is required")
    if not request.question_id:
        return _make_outcome("question_id is required")

    runner = runner_registry.get(request.prompt_request_id)
    if runner is None:
        logger.info(
            "AnswerQuestion: no active runner — late reply ignored",
            prompt_request_id=request.prompt_request_id,
            question_id=request.question_id,
        )
        return AnswerQuestionOutcome(AnswerQuestionResponse(delivered=False))

    try:
        # ``answer`` may be empty — per protocol that means "no
        # additional context", and the runner is expected to forward
        # verbatim.  No validation here.
        #
        # The RETURN is what makes ``delivered`` mean something. A runner can be
        # registered while the question itself is long gone (its card was
        # superseded, its login process died), and reporting delivery there
        # leaves the card claiming "checking…" for a verdict nobody will ever
        # produce. The gateway turns a False into a 409 that tells the person to
        # send their message again — which is the one case where they must.
        heard = await runner.answer_question(request.question_id, request.answer)
    except NotImplementedError as exc:
        return _make_outcome(
            f"runner does not implement answer_question: {exc}"
        )
    except Exception as exc:  # noqa: BLE001 — defensive
        return _make_outcome(
            f"runner.answer_question raised: {type(exc).__name__}: {exc}"
        )

    delivered = heard is not False  # a runner that reports nothing is trusted
    logger.info(
        "AnswerQuestion: %s",
        "delivered" if delivered else "nobody was waiting for it",
        prompt_request_id=request.prompt_request_id,
        question_id=request.question_id,
        answer_length=len(request.answer),
    )
    return AnswerQuestionOutcome(AnswerQuestionResponse(delivered=delivered))


__all__ = ["AnswerQuestionOutcome", "answer_question"]
