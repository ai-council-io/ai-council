"""The producer of `SecondPassVerdict`, and the one way it must not fail.

Block B6's mechanism was complete and had no maker: nothing in the product could
produce a verdict, so `may_publish_unconfirmed` was false on every run ever made.
These tests drive the maker — the reply reader — and the failure they guard is
narrow and expensive.

**The whole file exists for one asymmetry.** This pass REMOVES review comments,
so its mistakes are not noise:

    reads a refusal as an empty verdict  -> "checked, nothing to remove" about a
                                           run nothing checked, and the run may
                                           then go into somebody else's merge
                                           request with nobody confirming it
    reads an answer as a refusal         -> the comments stand and a person
                                           confirms them. Costs attention.

So every arm below asserts the DIRECTION as well as the value, and the control —
a verdict that genuinely refuted nothing — is what stops the assertions from
passing on a reader that can only ever answer "unreadable".
"""

from __future__ import annotations

import json
import re

import pytest
from agent_job_worker.activities.second_pass import (
    SecondPassError,
    build_second_pass_prompt,
)
from ai_council_shared.agent_job_contract import (
    SECOND_PASS_FIELDS,
    SECOND_PASS_INSTRUCTION,
    SECOND_PASS_REFUTED_KEY,
    SECOND_PASS_REQUIRED_FIELDS,
    JudgedFinding,
    SecondPassInput,
)
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.second_pass import PassOutcome, apply_second_pass
from review_service.domain.second_pass_reply import read_second_pass_reply

_INDEX = SECOND_PASS_FIELDS["index"]
_EVIDENCE = SECOND_PASS_FIELDS["evidence"]

#: A change a refutation can be grounded in. ``retry_count = 3`` IS in it;
#: ``total = compute(order)`` is not, and is the ungrounded quote below.
HUNKS = [
    Hunk(
        file_path="a.py",
        new_start=10,
        lines=(" def send(payload):", "+    retry_count = 3", " return post(payload)"),
    ),
]


def _finding(judgement: str, *, line: int | None = 11) -> ReviewFinding:
    """A finding whose words contain no PROTECTED subject.

    Deliberate, not incidental: `PROTECTED_SUBJECTS` vetoes removal on memory,
    concurrency and compatibility claims, so a test finding mentioning one could
    never be removed — and every "the finding was removed" assertion here would
    pass without the filter doing anything.
    """
    return ReviewFinding(
        rule="retries", judgement=judgement,
        places=(Place(file_path="a.py", line=line),),
    )


def _reply(*entries: tuple[int, str]) -> str:
    """A judge reply in the shape the CONTRACT declares, keys included."""
    return json.dumps({
        SECOND_PASS_REFUTED_KEY: [
            {_INDEX: number, _EVIDENCE: line} for number, line in entries
        ],
    })


# --- the reader: what makes a verdict, and what refuses to -------------------


def test_a_refusal_becomes_a_reason_and_never_an_empty_verdict() -> None:
    """The discriminating input of the whole block.

    An empty verdict here means "the pass ran and removed nothing", which is
    exactly what authorises publishing with nobody confirming. A model declining
    to look must not be able to spell that.
    """
    reading = read_second_pass_reply(
        "I'm sorry, I can't help with that.", shown=2, hunks=HUNKS,
    )

    assert reading.verdict.unreadable_reason, (
        "a refusal was read as a verdict — an empty `refuted` with no reason is "
        "PERFORMED, i.e. permission to publish a run nothing checked"
    )
    assert reading.verdict.refuted == frozenset()


def test_a_refusal_that_carries_an_array_is_still_a_refusal() -> None:
    """The input the arm above cannot distinguish, and the one that matters.

    Found by mutation: deleting the refusal check entirely left this file GREEN.
    A bare refusal carries no JSON, so `find_array_under` refuses it anyway — the
    reader looked broken in the right direction by accident, and the assertion
    was reading a coincidence.

    A refusal that ALSO emits the contract's empty object separates them, and it
    is not a contrived shape: a model that declines and then answers the letter
    of the format produces exactly this. Without the refusal check the reply
    parses cleanly to an empty verdict — PERFORMED, nothing to remove, publish
    without a person.

    The reason is asserted, not merely its presence: "the model refused" and "the
    reply did not follow the contract" send a reader to different systems.
    """
    reading = read_second_pass_reply(
        'I\'m sorry, I can\'t help with that.\n{"' + SECOND_PASS_REFUTED_KEY + '": []}',
        shown=2, hunks=HUNKS,
    )

    assert reading.verdict.refuted == frozenset()
    assert "did not answer" in reading.verdict.unreadable_reason, (
        "a refusal that emitted the contract's own empty object was read as a "
        "verdict that removed nothing — which is permission to publish"
    )


def test_a_verdict_that_refuted_nothing_is_readable() -> None:
    """The control, and without it every assertion here passes on a dead reader.

    A reader returning `unreadable_reason` unconditionally would satisfy the
    refusal arm, both index arms and the evidence arm. This is the one it fails.
    """
    reading = read_second_pass_reply(_reply(), shown=2, hunks=HUNKS)

    assert reading.verdict.unreadable_reason == ""
    assert reading.verdict.refuted == frozenset()
    assert reading.ungrounded == 0


def test_a_grounded_refutation_names_its_finding() -> None:
    """The other half of the control: removal has to be REACHABLE."""
    reading = read_second_pass_reply(
        _reply((2, "retry_count = 3")), shown=2, hunks=HUNKS,
    )

    assert reading.verdict.unreadable_reason == ""
    assert reading.verdict.refuted == frozenset({1})  # 1-based -> 0-based


def test_a_quote_that_is_not_in_the_change_costs_only_its_own_refutation() -> None:
    """Per-item, and the direction is what makes it right.

    The judge was told an ungrounded line is discarded, and discarding it KEEPS
    the comment — the way a filter that removes comments has to fail. The second
    entry proves the reply is still READ rather than abandoned.
    """
    reading = read_second_pass_reply(
        _reply((1, "total = compute(order)"), (2, "retry_count = 3")),
        shown=2, hunks=HUNKS,
    )

    assert reading.verdict.unreadable_reason == ""
    assert reading.verdict.refuted == frozenset({1})
    assert reading.ungrounded == 1


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (7, "a number nobody was shown"),
        (0, "the list is 1-based, so 0 names nothing"),
        (-1, "a negative comment number"),
    ],
)
def test_an_index_outside_the_shown_list_voids_the_whole_verdict(
    bad: int, why: str,
) -> None:
    """NOT per-item, and the difference from the evidence arm is the content.

    An index naming a comment nobody showed says the judge was counting a
    DIFFERENT list. Every other number in that reply is then equally unfounded —
    including the ones landing in range — so honouring them would let a miscount
    delete real findings. The second entry here is perfectly valid and must be
    discarded with the rest.
    """
    reading = read_second_pass_reply(
        _reply((bad, "retry_count = 3"), (1, "retry_count = 3")),
        shown=2, hunks=HUNKS,
    )

    assert reading.verdict.refuted == frozenset(), why
    assert reading.verdict.unreadable_reason


def test_a_boolean_index_is_refused_rather_than_read_as_one() -> None:
    """``True`` is an ``int`` in Python, so it would quietly become comment 1."""
    reading = read_second_pass_reply(
        json.dumps({SECOND_PASS_REFUTED_KEY: [
            {_INDEX: True, _EVIDENCE: "retry_count = 3"},
        ]}),
        shown=2, hunks=HUNKS,
    )

    assert reading.verdict.refuted == frozenset()
    assert "not a comment number" in reading.verdict.unreadable_reason


def test_a_reply_with_no_array_is_not_a_verdict_that_removed_nothing() -> None:
    """Prose in place of the contract is not an answer and must not read as one."""
    reading = read_second_pass_reply(
        "The comments all look reasonable to me.", shown=1, hunks=HUNKS,
    )

    assert reading.verdict.unreadable_reason
    assert "not the same as a verdict that refuted nothing" in (
        reading.verdict.unreadable_reason
    )


# --- through the filter: what a publisher actually reads ---------------------


def test_a_refused_pass_leaves_every_finding_and_moves_no_counter() -> None:
    """The end of the discriminating road, asserted where a publisher looks.

    `dropped_by_model` must be ABSENT, not zero: a zero is the claim "checked,
    nothing wrong", the one answer that lets an unchecked run publish itself.
    """
    findings = (
        _finding("this call never retries"),
        _finding("the payload is not logged"),
    )
    verdict = read_second_pass_reply(
        "I'm sorry, I can't do that.", shown=2, hunks=HUNKS,
    ).verdict

    surviving, report = apply_second_pass(findings, verdict=verdict)

    assert surviving == findings
    assert report.outcome is PassOutcome.NOT_PERFORMED
    assert report.dropped_by_model is None, (
        "a refused pass reported a NUMBER of model-dropped findings — a 0 here "
        "reads as 'checked, nothing wrong' about a pass that never happened"
    )
    assert report.may_publish_unconfirmed is False


def test_a_pass_that_ran_and_removed_nothing_carries_its_zero() -> None:
    """The control at the same hop: 0 and absent must stay distinguishable."""
    findings = (_finding("this call never retries"),)
    verdict = read_second_pass_reply(_reply(), shown=1, hunks=HUNKS).verdict

    surviving, report = apply_second_pass(findings, verdict=verdict)

    assert surviving == findings
    assert report.outcome is PassOutcome.PERFORMED
    assert report.dropped_by_model == 0
    assert report.may_publish_unconfirmed is True


def test_a_grounded_refutation_actually_removes_the_finding() -> None:
    """Removal is reachable — which is what makes every "kept" assertion mean something."""
    findings = (
        _finding("this call never retries"),
        _finding("the payload is not logged"),
    )
    verdict = read_second_pass_reply(
        _reply((1, "retry_count = 3")), shown=2, hunks=HUNKS,
    ).verdict

    surviving, report = apply_second_pass(findings, verdict=verdict)

    assert surviving == (findings[1],)
    assert report.outcome is PassOutcome.PERFORMED
    assert report.dropped_by_model == 1


# --- the seam: the prompt asks for what the reader reads ---------------------


_ASK = SecondPassInput(
    findings=[
        JudgedFinding(
            number=1, location="a.py:11",
            comment="this call never retries", reasoning="no retry is visible",
        ),
    ],
    hunks="--- a.py ---\n def send(payload):\n+    retry_count = 3",
)


def test_the_prompt_asks_for_exactly_the_keys_the_reader_reads() -> None:
    """Derived from the CONTRACT, read off the prompt's own output.

    Reading the module source would prove the AUTHOR knows the names. This
    executes `build_second_pass_prompt` and inspects the example the MODEL is
    shown. The measured failure it guards is a prompt asking for one spelling
    while the reader wants another: every item is then dropped and the run reads
    as "the judge found nothing to remove".
    """
    prompt = build_second_pass_prompt(_ASK)
    match = re.search(r'\{"' + SECOND_PASS_REFUTED_KEY + r'":.*?\]\}', prompt, re.S)

    assert match, "the prompt shows the model no example of the answer shape"
    example = match.group(0)
    for key in SECOND_PASS_REQUIRED_FIELDS:
        assert f'"{key}"' in example, (
            f"the reader requires {key!r} and the prompt's example never names it"
        )


def test_a_reply_built_from_the_contract_reaches_a_verdict() -> None:
    """The round trip, because agreeing on NAMES is not the same as agreeing.

    Between the two halves sit a 1-based numbering, an integer type and a
    grounding check against the change — any of which could reject an answer that
    is perfectly correct by key name.
    """
    prompt = build_second_pass_prompt(_ASK)
    assert "[1] a.py:11" in prompt, (
        "the comment is not numbered in the prompt, so the number the reader "
        "range-checks against is one the model was never shown"
    )

    reading = read_second_pass_reply(
        _reply((1, "retry_count = 3")), shown=1, hunks=HUNKS,
    )

    assert reading.verdict.unreadable_reason == ""
    assert reading.verdict.refuted == frozenset({0})


def test_the_instruction_tells_the_model_an_ungrounded_line_is_discarded() -> None:
    """The reader drops it silently; the model has to be told, or it cannot comply."""
    assert "VERBATIM" in SECOND_PASS_INSTRUCTION
    assert "discarded" in SECOND_PASS_INSTRUCTION


# --- asks that must not reach a model at all --------------------------------


def test_an_empty_comment_list_is_refused_before_a_model_is_spent() -> None:
    empty = SecondPassInput(findings=[], hunks="--- a.py ---\n+x = 1")

    with pytest.raises(SecondPassError, match="at least one comment"):
        build_second_pass_prompt(empty)


def test_a_change_with_no_diff_is_refused_because_the_verdict_would_be_empty() -> None:
    """The sharper of the two refusals.

    With no diff the judge's only ground is unavailable, so every honest answer
    is the empty one — and the empty answer is PERFORMED, which authorises
    publishing unconfirmed. That verdict must not be obtainable by asking a
    question that could not have had content.
    """
    no_change = SecondPassInput(findings=list(_ASK.findings), hunks="   \n  ")

    with pytest.raises(SecondPassError, match="needs the change"):
        build_second_pass_prompt(no_change)
