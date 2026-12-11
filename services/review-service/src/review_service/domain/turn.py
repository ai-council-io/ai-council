"""One model turn, turned into outcomes for the units it was asked about.

The unit of ACCOUNTING is a file; the unit of a model CALL is a group of related
files (a whole file judged beside its neighbours reads better than one judged
alone). So a turn answers for several units at once, and this module is the place
that splits one reply into their outcomes.

**The reply is judged before it is read.** `claude_bridge.llm_output.unusable_reason`
is the project's single judge of "is this an answer at all", and a second copy of
that rule is forbidden — refusal detection is a list of openers grown from observed
refusals, and a private copy stops growing with it.

The order is the whole point, and it has been got wrong here before: a refused
mentor WATCH once reached its eval counter, parsed to no steer, and closed the
turn as «Mentor watched this turn — no concerns». A model that declined to look,
rendered as a clean review. Parsing first and judging afterwards reproduces that,
one merge request further along.

## THREE outcomes for a reply, not two

A reply can be a refusal, an answer nobody could read, or an answer. The middle
one was unrepresentable until the reader gained it, and the gap was not cosmetic:
a caller holding only "findings or not" had to file an unreadable reply as CHECKED
with zero findings, which reads as "reviewed, no concerns" over an answer nobody
could parse. That is the same collapse the refusal branch above exists to prevent,
reached through a different door — and this project has now met it three times in
one subsystem (the empty reply at the dispatcher, the shapeless reply here, and
the mentor WATCH that started it).

Hence ``read`` returns a :class:`TurnReading` rather than a tuple of findings. The
name changed with the shape deliberately: a call site that still passes
``findings=`` fails loudly instead of silently keeping the old two-outcome
meaning.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ai_council_shared.agent_job_contract import Declarations, ReviewVerdict
from claude_bridge.llm_output import unusable_reason

from review_service.domain.finding import ReviewFinding
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.unit_identity import UnitKey

#: How much of the reviewer's own reason a failed unit carries. Enough for a sentence;
#: the reasons are counted by their text on the run's coverage, and a paragraph per
#: unit would turn that count into a list nobody can read.
_REASON_CHARS = 200


@dataclass(frozen=True)
class TurnReading:
    """What reading one reply produced: findings, or why it could not be read.

    Never both. An ``unreadable_reason`` means the reply was an answer the reader
    could not turn into findings at all — not that it found nothing, which is an
    ordinary result carried by an empty ``findings``.
    """

    findings: tuple[ReviewFinding, ...] = ()
    unreadable_reason: str = ""
    #: What the reviewer said it did with each file — see `ReadReply.declarations`.
    #: ``None`` (no array at all) keeps the old one-outcome-for-all reading.
    declarations: Declarations | None = None


def record_turn(
    ledger: Ledger,
    units: Sequence[UnitKey],
    *,
    reply: str,
    read: Callable[[str], TurnReading],
    answered_as: str = "",
) -> tuple[ReviewFinding, ...]:
    """Record what one model turn did for ``units``, and return its findings.

    ``answered_as`` is who ANSWERED the turn, as the host worker's endpoint named it
    (ADR-166) — recorded on every unit the usable reply accounts for, and on none when
    the reply was not an answer.

    A usable reply now says, per file, what the reviewer did with it (ADR-142), and
    each unit is recorded from ITS verdict: ``reviewed`` is CHECKED, ``could_not_review``
    is FAILED with the reviewer's reason, and a file the reply never names is FAILED —
    nothing vouched for it. Before that the whole call got ONE outcome, and a reviewer
    that had nothing it could judge answered `{"findings": []}` and made every unit it
    was given a clean review. A reply with no declarations at all (a worker older than
    the contract that asks for them) keeps that old reading.

    A reply that is not an answer — a refusal, or no text — lands every unit in
    ``FAILED`` carrying the cause, and ``read`` is never called. A usable
    reply lands them all in ``CHECKED``, including when it raises nothing: "I
    looked and found nothing" is an answer, and filing it as a failure would make
    a clean file indistinguishable from one nobody reviewed.

    Between those two sits the third: ``read`` returning an
    ``unreadable_reason``. That is an answer whose SHAPE defeated the reader, and
    it lands in ``FAILED`` too — with the reader's own sentence, because "the model
    refused" and "the model answered in prose" send whoever reads the coverage to
    different places.
    """
    # What this judge can still see (ADR-138): on a current worker, nothing. The worker
    # judges a refusal by the model's WORDS (`agent_runner.schema_answer`) and raises
    # it as the group's failure, and what it hands on is the schema object
    # re-serialised — never empty, and carrying no words to judge. It stays because
    # the reply's producer ships apart: a worker from before the structured output
    # hands the model's prose on, and this is the one place that reads it.
    reason = unusable_reason(reply)
    if reason:
        for key in units:
            ledger.record(key, Outcome.FAILED, reason=reason)
        return ()

    reading = read(reply)
    if reading.unreadable_reason:
        for key in units:
            ledger.record(key, Outcome.FAILED, reason=reading.unreadable_reason)
        return ()

    for key in units:
        outcome, why = _declared_outcome(reading.declarations, key.path)
        # Who answered rides with the unit only where the reply WAS an answer: a
        # refusal or an unreadable reply above records nobody (ADR-166).
        ledger.record(key, outcome, reason=why, answered_as=answered_as)
    return reading.findings


def _declared_outcome(declarations: Declarations | None, path: str) -> tuple[Outcome, str]:
    """One unit's outcome, from what the reviewer declared about its file."""
    if declarations is None:
        # A reply from before per-file verdicts: one answer for the whole call.
        return Outcome.CHECKED, ""
    verdict = declarations.verdict_for(path)
    if verdict is ReviewVerdict.REVIEWED:
        return Outcome.CHECKED, ""
    if verdict is ReviewVerdict.COULD_NOT_REVIEW:
        said = declarations.reason_for(path) or "it gave no reason"
        if len(said) > _REASON_CHARS:
            said = said[:_REASON_CHARS].rstrip() + "…"
        return Outcome.FAILED, f"the reviewer could not review this file: {said}"
    return Outcome.FAILED, (
        "the reviewer gave no verdict for this file, so nothing vouches for it"
    )
