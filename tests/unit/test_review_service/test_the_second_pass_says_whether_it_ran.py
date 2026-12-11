"""The filter's own honesty, which is the half its name hides.

"Second pass" sounds like *remove the wrong findings*. The load-bearing half is
the opposite: **a model that refused and a filter that found nothing to remove
must not produce the same output.** The design says it in two lines::

    the reply was read, nothing to drop  -> the pass RAN, the findings are confirmed
    the reply was not a reply            -> the pass DID NOT RUN, the findings stay,
                                            and not one counter moved

Without the second line the block becomes a second way to say something untrue:
"no findings were removed" would mean either "we checked and they are all sound"
or "we could not check", and only the first justifies publishing without a human
confirming each comment.

So the state *zero dropped by the model, no verdict* has to be unreachable, and
that is what this file asserts — not by inspecting a flag, but by asking for the
number: `dropped_by_model` is `None` without a verdict, never `0`. This is the
fourth quantity in this service that cannot be computed and must say so rather
than print a plausible zero.

**Two drop counts, not one, and the split is deliberate.** Ground A needs no
model — anchoring already searched every file's diff — so it is a fact this run
measured and always a number. Gating it behind a verdict no deployment produces
would leave the module unreachable, which this project forbids: a capability that
runs only on a configuration nobody ships is written, not built. Ground B is the
model's judgement and is absent without one.

## Ground A reads the anchoring STATE — it never searches again

The design orders `B4 → B6` for a reason that is easy to lose: anchoring stage 3
searches every file's diff so a finding can move to its real home, and ground A
("the code is not in the diff of its own file") would delete exactly what that
search exists to rescue. So the filter reads what anchoring already decided.

And what anchoring decided is FOUR different things, three of which must survive:

    NOT_IN_DIFF        nowhere in the change             -> ground A applies
    AMBIGUOUS          in more than one file             -> the code IS here
    ONLY_REMOVED       quoted from a deleted line        -> probably RIGHT
    FILE_NOT_SUPPLIED  the file never reached the model  -> never checked at all

A filter reading only "has no place" instead would drop all four. The last row is
the sharpest: on the supplied-diff road (source I4) every finding about a file
the caller withheld lands there, so that filter would silently delete the
findings whose material the product was never shown.

## What this module does NOT decide, stated where it is read

Ground B ("a line of the diff directly refutes the claim") and the
subject-substitution question are the MODEL's half — the design says so outright.
They arrive through the judge seam; nothing here approximates them. A run with no
judge reports `SKIPPED` and keeps everything, which is the truthful answer and
NOT the same as `PERFORMED`.
"""

from __future__ import annotations

import pytest
from ai_council_shared.severity import Severity
from review_service.domain.anchoring import Unplaceable
from review_service.domain.finding import ReviewFinding
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.run import GroupJudgement, run_review
from review_service.domain.second_pass import (
    Ground,
    PassOutcome,
    SecondPassVerdict,
    apply_second_pass,
)
from review_service.domain.unit_identity import DiffFile

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _reply,
    _rules,
)


def _finding(
    *,
    rule: str = "convention/thin-gateway",
    judgement: str = "this route holds business logic",
    unplaceable: Unplaceable | None = None,
    category: str = "layering",
    severity: Severity | None = Severity.MEDIUM,
) -> ReviewFinding:
    return ReviewFinding(
        rule=rule,
        judgement=judgement,
        places=(),
        unplaceable=unplaceable,
        severity=severity,
        category=category,
    )


# --- the pass declares itself, and a missing verdict is not a zero -------------


def test_a_pass_nobody_ran_keeps_everything_and_reports_no_number() -> None:
    """`SKIPPED` is not `PERFORMED` with nothing to do.

    The discriminating property is `dropped`: a pass that produced no verdict has
    not measured anything, so a `0` there would be the claim "we checked and
    removed none" — the exact substitution this block exists to prevent.
    """
    findings = (_finding(), _finding(judgement="another"))

    kept, report = apply_second_pass(findings, verdict=None)

    assert kept == findings
    assert report.outcome is PassOutcome.SKIPPED
    assert report.dropped_by_model is None
    assert report.reason, "a pass that did not run owes the reader a cause"
    assert not report.may_publish_unconfirmed


def test_a_refused_verdict_keeps_everything_and_still_reports_no_number() -> None:
    """The other way not to have a verdict, and it must not read as the first.

    A judge that was ASKED and did not answer is a fault; a judge nobody asked is
    a configuration. Both keep every finding, and folding them would send half the
    readers to fix the wrong system.
    """
    findings = (_finding(),)

    kept, report = apply_second_pass(
        findings, verdict=SecondPassVerdict(unreadable_reason="the model refused"),
    )

    assert kept == findings
    assert report.outcome is PassOutcome.NOT_PERFORMED
    assert report.dropped_by_model is None
    assert "refused" in report.reason
    assert not report.may_publish_unconfirmed


def test_a_pass_that_ran_and_dropped_nothing_reports_a_zero() -> None:
    """The control, and without it every assertion above passes on a dead filter.

    `dropped_by_model = 0` is a MEASUREMENT here — the pass ran, looked, and
    removed nothing. It is the one state that justifies publishing without a human
    confirming each comment, and it must be reachable.
    """
    findings = (_finding(), _finding(judgement="another"))

    kept, report = apply_second_pass(findings, verdict=SecondPassVerdict())

    assert kept == findings
    assert report.outcome is PassOutcome.PERFORMED
    assert report.dropped_by_model == 0
    assert report.dropped_mechanically == 0
    assert report.may_publish_unconfirmed


# --- ground A, read from the anchoring state -----------------------------------


def test_a_quote_found_nowhere_in_the_change_is_dropped() -> None:
    """Ground A, and the only cause that carries it."""
    doomed = _finding(unplaceable=Unplaceable.NOT_IN_DIFF)
    sound = _finding(judgement="a real one")

    kept, report = apply_second_pass((doomed, sound), verdict=SecondPassVerdict())

    assert kept == (sound,)
    assert report.dropped_mechanically == 1
    assert report.by_ground == {Ground.NOT_IN_THE_CHANGE: 1}


@pytest.mark.parametrize(
    "cause",
    [Unplaceable.AMBIGUOUS, Unplaceable.ONLY_REMOVED, Unplaceable.FILE_NOT_SUPPLIED],
)
def test_the_other_three_unplaceable_causes_survive(cause: Unplaceable) -> None:
    """The three populations a "has no place" filter would have deleted.

    Each says something ground A does not: the code is in the change but in more
    than one file; the code is on the removed side, which makes the finding
    probably RIGHT; the file never reached the reviewer, so nothing about it was
    checked. Parametrised rather than written once, because a filter that reads
    only the emptiness passes a single-case test on whichever case its author picked.
    """
    finding = _finding(unplaceable=cause)

    kept, report = apply_second_pass((finding,), verdict=SecondPassVerdict())

    assert kept == (finding,)
    assert report.dropped_mechanically == 0


def test_a_placed_finding_is_never_touched_by_ground_a() -> None:
    """The positive control for the population ground A must not reach."""
    finding = _finding()

    kept, _ = apply_second_pass((finding,), verdict=SecondPassVerdict())

    assert kept == (finding,)


# --- the vetoes, which outrank every ground ------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "this frees the buffer twice",
        "the two threads race on this counter",
        "the declaration no longer matches its definition",
        "this changes the behaviour of every existing caller",
        "the parameter is never used",
    ],
)
def test_a_protected_topic_is_kept_even_on_ground_a(text: str) -> None:
    """On a protected topic the filter is forbidden to be sure it is right.

    These are the subjects where being wrong is expensive and the model's own
    confidence is worth least: memory, concurrency, declaration consistency, a
    behaviour or compatibility change, an unused parameter. Ground A is the
    strongest mechanical ground there is, and it still loses to them.

    The detector is a keyword veto and therefore crude — deliberately. It fails
    toward KEEPING, so its false positives cost one comment and its false
    negatives are what the grounds below already handle.
    """
    finding = _finding(judgement=text, unplaceable=Unplaceable.NOT_IN_DIFF)

    kept, report = apply_second_pass((finding,), verdict=SecondPassVerdict())

    assert kept == (finding,)
    assert report.dropped_mechanically == 0
    assert report.protected == 1


def test_a_low_severity_finding_is_not_dropped_for_being_minor() -> None:
    """"Low value" is not "incorrect", and the design puts that BEFORE the grounds.

    A filter that removes trivia is a different product: it decides what is worth
    a person's attention, which is the reader's job. This one removes only what is
    demonstrably wrong.
    """
    finding = _finding(severity=Severity.INFO, judgement="a nitpick")

    kept, report = apply_second_pass((finding,), verdict=SecondPassVerdict())

    assert kept == (finding,)
    assert report.dropped_mechanically == 0
    assert report.dropped_by_model == 0


# --- what a missing verdict may and may not do ---------------------------------


def test_ground_a_fires_without_a_verdict_because_it_needs_no_judgement() -> None:
    """The reachability half, and it is why the counts are split.

    Anchoring already searched every file's diff, so "the quoted code appears
    nowhere in this change" is a fact this run MEASURED. Gating it behind a
    verdict no deployment produces would leave the whole module unreachable —
    built, switched off, and indistinguishable from working.
    """
    doomed = _finding(unplaceable=Unplaceable.NOT_IN_DIFF)
    sound = _finding(judgement="a real one")

    kept, report = apply_second_pass((doomed, sound), verdict=None)

    assert kept == (sound,)
    assert report.dropped_mechanically == 1
    # …and the model's half is still absent, so this run may not publish itself.
    assert report.dropped_by_model is None
    assert not report.may_publish_unconfirmed


def test_no_finding_is_ever_removed_on_a_judgement_nobody_made() -> None:
    """The design's forbidden state, asserted as an impossibility.

    Ground B removes a finding because a MODEL said a line refutes it. Without a
    verdict there is no such statement, so nothing may leave by that ground — and
    the count must be absent rather than zero, because a `0` reads as "checked,
    nothing refuted".

    Driven over every way of not having a verdict, so a future outcome value
    cannot be added without either satisfying this or failing here. The finding is
    deliberately one ground A does NOT reach: otherwise its survival would be
    explained by the wrong mechanism and the assertion would prove nothing.
    """
    finding = _finding(unplaceable=Unplaceable.ONLY_REMOVED)

    for verdict in (None, SecondPassVerdict(unreadable_reason="no answer")):
        kept, report = apply_second_pass((finding,), verdict=verdict)

        assert kept == (finding,), (
            f"a pass with no verdict ({report.outcome}) removed a finding by the "
            "model's ground — its removal rests on a judgement nobody made"
        )
        assert report.dropped_by_model is None
        assert Ground.REFUTED_BY_A_LINE not in report.by_ground


def test_a_refusal_carrying_refutations_is_refused_at_construction() -> None:
    """The same impossibility one layer down, where it cannot be forgotten.

    A verdict that could not be read has nothing to say about any finding.
    Accepting both halves would let a caller assemble "the model refused, and
    here is what it wanted removed" — silence with the force of a judgement.
    """
    with pytest.raises(ValueError, match="carries no refutations"):
        SecondPassVerdict(refuted=frozenset({0}), unreadable_reason="refused")


# --- the whole run, where the pieces have to meet -------------------------------


@pytest.mark.asyncio
async def test_a_run_with_no_judge_reports_the_pass_as_skipped_and_still_drops() -> None:
    """The two halves meeting, on a finding that quotes code nowhere in the diff.

    Driven through the real `run_review` rather than the filter alone, because the
    cause has to survive three hops to get here: anchoring decides it, the finding
    carries it, the filter reads it. Any one of them dropping the cause leaves a
    filter that cannot fire and a test on the filter alone that still passes.

    Both halves of the answer are asserted. The finding goes — ground A is a
    measurement — and the report still says the model never looked, which is what
    stops this run being published without a person confirming it.
    """
    judge = _Judge(root=GroupJudgement(reply=_reply(
        file="a.py", quote="a fragment that is nowhere in this change",
    )))

    report = await run_review(
        **_LINE,
        files=[DiffFile(operation="modified", path="a.py")],
        hunks=[_hunk("a.py")],
        rules=_rules("a.py"),
        reviewer=_REVIEWER,
        overlay=_OVERLAY,
        stored={},
        judge=judge,
        allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY, whole_change=False,
    )

    assert report.findings == (), "ground A did not remove a quote found nowhere"
    assert report.second_pass is not None
    assert report.second_pass.outcome is PassOutcome.SKIPPED
    assert report.second_pass.dropped_mechanically == 1
    assert report.second_pass.dropped_by_model is None
    assert not report.second_pass.may_publish_unconfirmed


@pytest.mark.asyncio
async def test_the_placement_counts_still_report_what_anchoring_found() -> None:
    """The two numbers that may legitimately disagree, asserted together.

    `placement` says what the run could place; `findings` says what it stands
    behind. A removed finding is counted in the first and absent from the second,
    and a reader who summed them would otherwise call it a discrepancy.
    """
    judge = _Judge(root=GroupJudgement(reply=_reply(
        file="a.py", quote="a fragment that is nowhere in this change",
    )))

    report = await run_review(
        **_LINE,
        files=[DiffFile(operation="modified", path="a.py")],
        hunks=[_hunk("a.py")],
        rules=_rules("a.py"),
        reviewer=_REVIEWER,
        overlay=_OVERLAY,
        stored={},
        judge=judge,
        allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY, whole_change=False,
    )

    assert report.placement is not None
    assert report.placement.unplaced == 1
    assert report.findings == ()
