"""The self-correction POLICY, independent of what performs the attempt.

The mechanism was built for one substrate (an LLM client with an API key) and then found to be
sitting on a path this product deliberately keeps switched off. The live substrate is a headless
`claude -p` process on the host agent-job-worker. Rather than copy the policy into the second
place, the policy lives here and each substrate supplies an `ask`.

What the core owns, and what these tests pin:

* one retry, never a loop (`MAX_ATTEMPTS = 2`);
* the retry prompt carries three things — the original request, what the model actually sent,
  and the problem — because a repeat of the identical request is a coin flip, not a correction;
* the outcome distinguishes THREE endings that a retry counter collapses into one number:
  valid first time, valid after correction, and still invalid after correction;
* a fourth ending the original design could not express: the correction was never ATTEMPTED,
  and why. Without it, `corrected=False` means both "we paid for a retry and got nothing" and
  "we never paid" — which is the same measurement sin the metric exists to avoid.

The `correcting` flag handed to `ask` is load-bearing rather than informational: the batch jobs
must run their correction with NO tools, because their agents hold knowledge-WRITE tools and a
blind re-run would duplicate entries. The flag is what lets an adapter change the invocation,
not merely the prompt.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_shared.self_correct import (
    MAX_ATTEMPTS,
    Attempt,
    CorrectedResult,
    Correction,
    correction_prompt,
    run_with_self_correction,
)


def _needs_answer_key(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    """A validator in the shape the core expects: (value, problem)."""
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None, "the reply is not JSON"
    if "answer" not in parsed:
        return None, 'the object is missing the required "answer" field'
    return parsed, None


class _Asker:
    """Returns the queued texts in order, recording each prompt and its posture."""

    def __init__(self, *texts: str) -> None:
        self._texts = list(texts)
        self.prompts: list[str] = []
        self.postures: list[bool] = []

    async def __call__(self, prompt: str, *, correcting: bool) -> Attempt:
        self.prompts.append(prompt)
        self.postures.append(correcting)
        i = min(len(self.prompts) - 1, len(self._texts) - 1)
        return Attempt(text=self._texts[i])


def _retry(original: str, sent: str, problem: str) -> Correction:
    return Correction(prompt=correction_prompt(original, sent, problem))


@pytest.mark.asyncio
class TestOneRetryThatEarnsItsCost:
    async def test_a_valid_first_answer_costs_one_attempt(self) -> None:
        ask = _Asker('{"answer": "fine"}')
        r = await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert (r.attempts, r.problem, r.corrected) == (1, None, False)
        assert len(ask.prompts) == 1, "a retry was spent on a valid answer"

    async def test_a_planted_invalid_answer_is_fixed_on_the_second_pass(self) -> None:
        ask = _Asker('{"reply": "wrong"}', '{"answer": "right"}')
        r = await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert r.value == {"answer": "right"}
        assert (r.attempts, r.problem, r.corrected) == (2, None, True)

    async def test_a_model_that_never_complies_stops_after_two_attempts(self) -> None:
        ask = _Asker('{"reply": "still wrong"}')
        r = await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert len(ask.prompts) == MAX_ATTEMPTS == 2
        assert r.value is None
        assert r.problem is not None
        assert r.corrected is False


@pytest.mark.asyncio
class TestAValidatorThatReadsIsAwaited:
    """A validator may need I/O to judge an answer — the knowledge reviewer's grounds are checked
    against bodies it reads through the gateway (R-KR-16). It returns an awaitable, and the core
    awaits it on every attempt rather than unpacking a coroutine."""

    async def test_an_awaitable_verdict_is_awaited_and_corrected(self) -> None:
        judged: list[str] = []

        async def reads_to_judge(raw: str) -> tuple[dict[str, Any] | None, str | None]:
            judged.append(raw)
            return _needs_answer_key(raw)

        ask = _Asker('{"reply": "wrong"}', '{"answer": "right"}')
        r = await run_with_self_correction(ask, "u", reads_to_judge, correct=_retry)
        assert r.value == {"answer": "right"}
        assert (r.attempts, r.corrected) == (2, True)
        assert judged == ['{"reply": "wrong"}', '{"answer": "right"}']


@pytest.mark.asyncio
class TestTheRetryPromptCarriesThreeThings:
    """Any one of them missing turns the correction back into a repeat."""

    async def test_it_carries_the_problem(self) -> None:
        ask = _Asker('{"reply": "wrong"}', '{"answer": "ok"}')
        await run_with_self_correction(ask, "the question", _needs_answer_key, correct=_retry)
        assert 'missing the required "answer" field' in ask.prompts[1]

    async def test_it_keeps_the_original_request(self) -> None:
        ask = _Asker('{"reply": "wrong"}', '{"answer": "ok"}')
        await run_with_self_correction(ask, "the question", _needs_answer_key, correct=_retry)
        assert "the question" in ask.prompts[1]

    async def test_it_shows_what_the_model_actually_sent(self) -> None:
        ask = _Asker('{"reply": "wrong"}', '{"answer": "ok"}')
        await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert '{"reply": "wrong"}' in ask.prompts[1]


@pytest.mark.asyncio
class TestThePostureReachesTheAdapter:
    """The batch jobs correct with NO tools; without this flag they cannot."""

    async def test_the_first_pass_is_not_a_correction(self) -> None:
        ask = _Asker('{"answer": "ok"}')
        await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert ask.postures == [False]

    async def test_the_second_pass_is_marked_as_one(self) -> None:
        ask = _Asker('{"reply": "wrong"}', '{"answer": "ok"}')
        await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert ask.postures == [False, True]


@pytest.mark.asyncio
class TestTheFourthEnding:
    """"No correction was attempted" is not the same as "the correction failed"."""

    async def test_a_declined_correction_records_why(self) -> None:
        ask = _Asker('{"reply": "wrong"}')

        def _decline(original: str, sent: str, problem: str) -> Correction:  # noqa: ARG001
            return Correction(declined="the budget was spent on the first pass")

        r = await run_with_self_correction(ask, "u", _needs_answer_key, correct=_decline)
        assert len(ask.prompts) == 1, "a declined correction still made a request"
        assert r.attempts == 1
        assert r.corrected is False
        assert r.skipped == "the budget was spent on the first pass"
        assert r.problem is not None, "the original fault must survive the decline"

    async def test_a_caller_that_never_corrects_says_so(self) -> None:
        ask = _Asker('{"reply": "wrong"}')
        r = await run_with_self_correction(ask, "u", _needs_answer_key, correct=None)
        assert len(ask.prompts) == 1
        assert r.skipped, "silence here is indistinguishable from a failed retry"

    async def test_a_correction_that_ran_is_not_marked_skipped(self) -> None:
        ask = _Asker('{"reply": "wrong"}', '{"answer": "ok"}')
        r = await run_with_self_correction(ask, "u", _needs_answer_key, correct=_retry)
        assert r.skipped == ""


@pytest.mark.asyncio
class TestFailuresNeverEscape:
    async def test_a_failed_first_pass_becomes_the_problem(self) -> None:
        async def _broken(prompt: str, *, correcting: bool) -> Attempt:  # noqa: ARG001
            return Attempt(failure="the model call failed: exploded")

        r = await run_with_self_correction(_broken, "u", _needs_answer_key, correct=_retry)
        assert r.value is None
        assert r.problem is not None
        assert "exploded" in r.problem

    async def test_a_failure_on_the_retry_keeps_the_original_problem(self) -> None:
        """The caller should learn what the model got WRONG, not only that the retry died."""
        calls: list[str] = []

        async def _dies_second(prompt: str, *, correcting: bool) -> Attempt:  # noqa: ARG001
            calls.append(prompt)
            if len(calls) == 1:
                return Attempt(text="{}")
            return Attempt(failure="died on retry")

        r = await run_with_self_correction(_dies_second, "u", _needs_answer_key, correct=_retry)
        assert r.problem is not None
        assert "answer" in r.problem, "the retry's transport error buried the real fault"


class TestTheOutcomeShape:
    def test_corrected_is_derived_not_stored(self) -> None:
        assert CorrectedResult(value=1, attempts=2).corrected is True
        assert CorrectedResult(value=1, attempts=1).corrected is False
        assert CorrectedResult(value=None, attempts=2, problem="bad").corrected is False

    def test_a_skipped_correction_never_reads_as_corrected(self) -> None:
        r = CorrectedResult(value=None, attempts=1, problem="bad", skipped="no budget")
        assert r.corrected is False
