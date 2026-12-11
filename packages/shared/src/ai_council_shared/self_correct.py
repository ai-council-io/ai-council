"""Hand the model its own errors, once — the policy, separated from the substrate.

## Why this lives in shared

The mechanism was built against one substrate: an `LLMClient` holding an API key. That path was
switched off in this product by decision, not by omission — `provider: none` with a key present —
and it has since been removed outright (ADR-072). The substrate that actually runs LLM work is
`agent-job-worker` (ADR-055): a host-side Temporal worker spawning headless ``claude -p``. A
policy that lives in one service cannot reach the other, and copying it would give the project
two copies of a rule that must not drift.

So the policy lives here and the substrate supplies an ``ask``: agent-job-worker adapts a
subprocess run and adds the budget arithmetic. It stays in shared rather than moving into the
worker because it is a POLICY — one retry, the three-part correction prompt, the four endings —
and the next substrate that needs it must not have to copy it.

## Why the errors go back, and why exactly one retry

Re-sending the identical request is not self-correction — it is a coin flip, and at this project's
temperature (0.1) it is a coin that mostly lands the same way. The second pass is different only
because the model is TOLD what was wrong, SHOWN what it actually sent, and GIVEN the original
request again so it still knows what it was answering. Drop any one of the three and it degrades
back into a repeat.

One retry, not a loop. A model that cannot satisfy a contract when shown its own violation will
not satisfy it on the fifth attempt, and every attempt costs a request on a path someone waits for.

## The outcome separates four endings, because a retry counter separates none of them

"How many retries were needed" reads 2 both when correction worked and when it did not, so it
cannot tell a working self-correction from a broken one. `corrected` is the number worth watching:
it says how often the retry EARNED its extra request. `attempts` rides beside it as the COST.

And `skipped` carries the fourth ending — the correction was never attempted, and why. Without it,
`corrected=False` means both "we paid for a retry and got nothing" and "we never paid", which is
the exact conflation this metric exists to prevent.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

__all__ = [
    "MAX_ATTEMPTS",
    "Attempt",
    "Correction",
    "CorrectedResult",
    "Corrector",
    "Validator",
    "correction_prompt",
    "run_with_self_correction",
]

logger = logging.getLogger(__name__)

#: One initial attempt plus one correction. See the module docstring for why this is not a loop
#: with a bigger bound.
MAX_ATTEMPTS = 2


@dataclass(frozen=True)
class Attempt:
    """What one pass produced, or why it could not be made.

    ``failure`` is for a pass that never yielded text — a transport error, a spawn failure, a
    timeout. It is NOT for an answer that came back and turned out to be unusable; that is a
    validation ``problem``, and the difference decides whether a correction is worth attempting.
    """

    text: str = ""
    failure: str = ""


@dataclass(frozen=True)
class Correction:
    """The retry to make, or the reason there will not be one.

    Two fields rather than an optional prompt, because "no correction" must arrive with its cause
    attached. A bare ``None`` would reach the outcome as an unexplained absence, and an absence
    nobody can explain is one nobody fixes.
    """

    prompt: str = ""
    declined: str = ""


#: Judges one answer: ``(value, problem)``, or an awaitable of it. A validator may need I/O to
#: judge — the knowledge reviewer's grounds are checked against bodies read through the gateway
#: (R-KR-16) — and the core awaits whatever it returns rather than unpacking a coroutine.
Validator = Callable[[str], tuple[Any, str | None] | Awaitable[tuple[Any, str | None]]]

#: Builds the retry for a rejected answer, or declines it with a reason. Receives the original
#: request, what the model sent, and the problem — in that order.
Corrector = Callable[[str, str, str], Correction]


@dataclass(frozen=True)
class CorrectedResult:
    """What came back, what it cost, and — when it failed — why."""

    value: Any
    attempts: int
    problem: str | None = None
    #: Why no correction was attempted. Empty when one was made or none was needed.
    skipped: str = ""

    @property
    def corrected(self) -> bool:
        """The retry produced a valid answer the first attempt had not.

        The number worth reporting over time: how often self-correction earned its extra request,
        which neither `attempts` nor `problem` says on its own.
        """
        return self.attempts > 1 and self.problem is None


class _Ask(Protocol):
    """One pass at the question.

    ``correcting`` is load-bearing, not informational. The batch jobs must run their correction
    with NO tools, because their agents hold knowledge-WRITE tools and a blind re-run would
    duplicate entries. This flag is what lets an adapter change the INVOCATION rather than only
    the prompt.
    """

    def __call__(self, prompt: str, /, *, correcting: bool) -> Awaitable[Attempt]: ...


def correction_prompt(original_request: str, sent: str, problem: str) -> str:
    """The retry's prompt: the original request, what was sent, and what was wrong with it.

    All three are needed. Without the original request the model no longer knows what it was
    answering; without the text it must guess which part broke; without the problem this is just
    a repeat.
    """
    return (
        f"{original_request}\n\n"
        "---\n"
        "Your previous reply was rejected.\n\n"
        f"What you sent:\n{sent}\n\n"
        f"What was wrong: {problem}\n\n"
        "Reply again, correcting exactly that. Return only the required output."
    )


async def run_with_self_correction(
    ask: _Ask,
    user: str,
    validate: Validator,
    *,
    correct: Corrector | None,
) -> CorrectedResult:
    """Ask, validate, and on a problem ask once more with the problem attached.

    ``validate`` returns ``(value, problem)``, or an awaitable of it. Making it return the VALUE
    means the parser and the validator are the same function, so a job cannot parse successfully
    and validate separately — which is how a malformed answer used to travel one layer further
    than it should have.

    ``correct=None`` means this caller never corrects. That is a legitimate posture (an
    interactive click a human will simply repeat), but it must be stated rather than defaulted:
    the outcome then carries a ``skipped`` reason instead of looking like a retry that failed.

    Never raises. A failed pass, an answer that stays invalid, and a correction that was declined
    all come back as fields on the result, because a caller that only learns "no value" cannot
    report why.
    """
    prompt = user
    correcting = False
    last_problem: str | None = None
    attempts = 0

    while attempts < MAX_ATTEMPTS:
        attempts += 1
        outcome = await ask(prompt, correcting=correcting)

        if outcome.failure:
            # Keep the ORIGINAL validation problem when there was one: the caller should learn
            # what the model got wrong, not only that the retry's transport died.
            reason = last_problem or outcome.failure
            logger.warning("Self-correction attempt %d failed: %s", attempts, outcome.failure)
            return CorrectedResult(value=None, attempts=attempts, problem=reason)

        judged = validate(outcome.text)
        if inspect.isawaitable(judged):
            judged = await judged
        value, problem = judged
        if problem is None:
            return CorrectedResult(value=value, attempts=attempts)

        last_problem = problem
        if attempts >= MAX_ATTEMPTS:
            break

        if correct is None:
            return CorrectedResult(
                value=None, attempts=attempts, problem=problem,
                skipped="this job does not attempt corrections",
            )

        decision = correct(user, outcome.text, problem)
        if decision.declined:
            logger.info("Correction declined (%s) after: %s", decision.declined, problem)
            return CorrectedResult(
                value=None, attempts=attempts, problem=problem, skipped=decision.declined,
            )

        logger.info("Retrying with the model's own error: %s", problem)
        prompt = decision.prompt
        correcting = True

    return CorrectedResult(value=None, attempts=attempts, problem=last_problem)
