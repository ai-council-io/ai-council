"""The filter that removes a finding only when something demonstrates it is wrong.

Block B6 of the review design (knowledge base: grounds
`knowledge/decision/2b6b81a74c6f4009b67f34c63e081504`, ordering and pass rules
`knowledge/decision/cf21c47ff4bd42bc8c3991e507b8ce40`). Its name says *filter* and its
load-bearing half is the opposite: **a model that refused and a filter that found
nothing to remove must not produce the same output.**

    the reply was read, nothing to drop  -> the pass RAN, the findings are confirmed
    the reply was not a reply            -> the pass DID NOT RUN, the findings stay,
                                            and not one counter moved

Without the second line "no findings were removed" means either "we checked and
they are sound" or "we could not check" — and only the first justifies publishing
into somebody else's merge request without a human confirming each comment. So
`dropped_by_model` is `None` when there was no verdict, never `0`: a count over a
judgement nobody made is not a small number.

## What this module does NOT decide

Ground B of the design — *a specific line of the diff directly refutes the
finding's main claim* — and the subject-substitution question are the MODEL's
half, and the design says so outright. They arrive through `SecondPassVerdict`;
nothing here approximates them, because an approximation would be a mechanical
judgement wearing a model's authority.

**The verdict is produced by `TemporalSecondPassJudge`** (`second_pass_judge.py`,
wired in `main.build_servicer`), which runs `SecondPassWorkflow` on the host worker.
Until that judge existed (measured 2026-09-02) `outcome` was `SKIPPED` on every run;
since 2026-09-23 a branch run is judged against the hunks it placed its findings in
(`run.py`, `placed_against`), measured live on git_test: run 7ad7bccf came back
`second_pass: performed`. Each authored finding carries the outcome of the pass
that judged it (`second_pass` on the node), because a line shows findings of many
runs side by side — which is what lets a publisher skip the separate confirmation
for exactly the findings this pass checked (`may_publish_unconfirmed`, per run;
the review page's control, per finding).

## Why ground A runs anyway, and why that is not the forbidden state

Ground A needs no model — anchoring already searched every file's diff, so "the
quoted code appears nowhere in this change" is a FACT this run measured, not a
judgement somebody made. Gating it behind a verdict that no deployment produces
would leave the whole module unreachable, which this project forbids outright: a
capability that runs only on a configuration nobody ships is written, not built.

So the two halves are counted APART and neither is folded into the other::

    dropped_mechanically   ground A — always a measurement
    dropped_by_model       ground B — None when there was no verdict

The state the design forbids is "findings removed on a judgement nobody made",
and that stays unreachable: without a verdict `dropped_by_model` is `None` and
not one finding leaves by ground B.

## Ground A reads the anchoring STATE and never searches again

The design orders `B4 → B6` because anchoring stage 3 searches every file's diff
so a finding can move to its real home, and ground A — *the code is not in the
diff of its own file* — would delete exactly what that search exists to rescue.

What anchoring decided is FOUR things, and three of them must survive::

    NOT_IN_DIFF        nowhere in the change             -> ground A applies
    AMBIGUOUS          in more than one file             -> the code IS here
    ONLY_REMOVED       quoted from a deleted line        -> probably RIGHT
    FILE_NOT_SUPPLIED  the file never reached the model  -> never checked at all

A filter reading only whether a finding HAS a place would drop all four, and the last
row is the sharpest: on the supplied-diff road every finding about a file the caller
withheld lands there.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from review_service.domain.anchoring import Unplaceable
from review_service.domain.finding import ReviewFinding


class PassOutcome(StrEnum):
    """Whether the second pass happened, and — when it did not — which way.

    Three values, not two. `SKIPPED` is a configuration (nobody asked) and
    `NOT_PERFORMED` is a fault (it was asked and did not answer); one value for
    both would send half the readers to fix the wrong system, and this service
    already keeps that distinction for rule sets and for coverage.
    """

    PERFORMED = "performed"
    #: Asked, and the answer was not an answer.
    NOT_PERFORMED = "not_performed"
    #: Never asked — no judge is configured on this deployment.
    SKIPPED = "skipped"


class Ground(StrEnum):
    """Why a finding was removed. Every drop names exactly one.

    A drop with no ground would be indistinguishable from a finding the model
    never produced — the same collapse one cause per unplaced finding
    (`ReviewFinding.unplaceable`) exists to stop one layer down.
    """

    #: The design's ground A, in its mechanisable form: anchoring searched every
    #: file's diff and found the quoted fragment nowhere.
    NOT_IN_THE_CHANGE = "the quoted code appears nowhere in this change"
    #: The design's ground B. Produced by the MODEL, never derived here.
    REFUTED_BY_A_LINE = "a line of this change directly refutes the claim"


#: Subjects on which the filter is forbidden to be sure it is right.
#:
#: Memory, concurrency, declaration consistency, a behaviour or compatibility
#: change, an unused parameter. The design puts this veto ABOVE both grounds:
#: these are where being wrong is expensive and where a model's confidence in its
#: own refutation is worth least.
#:
#: A keyword veto is crude, and deliberately so — it fails toward KEEPING, so a
#: false positive costs one comment a person reads and dismisses. It is NOT a
#: registry whose completeness decides correctness: a subject it fails to
#: recognise simply falls through to the grounds, which is where every finding
#: started. That is why this list can be short without being a latent defect.
PROTECTED_SUBJECTS: tuple[str, ...] = (
    # memory: sizes, bounds, lifetime, null dereference
    "memory", "buffer", "bounds", "out of range", "null", "nil ", "dereference",
    "free", "leak", "overflow", "underflow", "allocat",
    # concurrency
    "thread", "race", "concurren", "lock", "deadlock", "atomic", "async",
    # consistency of declarations
    "declaration", "signature", "prototype", "definition no longer",
    "no longer matches",
    # behaviour / compatibility
    "behaviour", "behavior", "compatib", "breaking change", "existing caller",
    # an unused parameter
    "never used", "unused",
)


@dataclass(frozen=True)
class SecondPassVerdict:
    """What the MODEL said about the findings it was shown.

    ``refuted`` holds the indices of findings a diff line directly refutes —
    ground B, which only the model can decide. Empty is an ordinary answer
    ("nothing to remove") and is NOT the same as no verdict at all.

    ``unreadable_reason`` non-empty means the reply was not an answer. Never both:
    a refusal carries no refutations, and reading indices off a refusal would give
    a model's silence the force of a judgement.
    """

    refuted: frozenset[int] = frozenset()
    unreadable_reason: str = ""
    #: Findings the pass could NOT check, when it could check others (ADR-169): the pass is
    #: asked in bounded parts, and a part that failed — or a comment pointing at more material
    #: than one ask may carry — leaves its findings unjudged. ``refuted`` then holds what the
    #: parts that WERE judged refuted, and ``unreadable_reason`` says why the rest stand
    #: unchecked. Empty on a pass that judged everything, and on one that judged nothing.
    unchecked: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        if self.unreadable_reason and self.refuted and not self.unchecked:
            msg = (
                "a verdict that could not be read carries no refutations — "
                "reading them off a refusal would let silence remove a finding"
            )
            raise ValueError(msg)
        if self.unchecked and not self.unreadable_reason:
            msg = (
                "a pass that left findings unchecked must say why — without the reason it "
                "reads as a pass that checked them"
            )
            raise ValueError(msg)
        if self.refuted & self.unchecked:
            msg = "a finding cannot be both refuted and unchecked"
            raise ValueError(msg)


@dataclass(frozen=True)
class SecondPassReport:
    """What the pass did, in the shape a reader and a publisher both act on.

    Two drop counts, kept apart because they have different provenance: one is a
    fact this run measured, the other is a judgement somebody made. Folding them
    would let a run with no verdict report a number that looks like a check.
    """

    outcome: PassOutcome
    #: Why the MODEL's half is not `PERFORMED`. Empty exactly when it is.
    reason: str = ""
    #: Removed by ground A — a fact this run measured, so always a number.
    dropped_mechanically: int = 0
    #: Removed by ground B, or ``None`` when the model produced no verdict.
    #:
    #: The whole contract of this field: a count over a judgement nobody made is
    #: not a number, and a `0` here is the claim "checked, nothing wrong" — the one
    #: thing that would let an unchecked run publish itself.
    dropped_by_model: int | None = None
    #: Removals per ground. Empty when nothing was dropped; absent grounds are
    #: absent rather than zeroed, for the same reason `rule_reach` is.
    by_ground: Mapping[Ground, int] = field(default_factory=dict)
    #: How many findings a veto saved from a ground that would have removed them.
    #:
    #: Counted rather than inferred: "the filter had grounds and did not use them"
    #: is the number that says whether the veto is doing anything, and without it
    #: a veto that never fires looks identical to one that fires constantly.
    protected: int = 0

    @property
    def may_publish_unconfirmed(self) -> bool:
        """Whether this run may be published without a person confirming each comment.

        The design's rule, in one place instead of in every publisher: a run whose
        second pass did not happen carries findings nothing checked against the
        change, and in somebody else's merge request an unchecked comment costs
        trust rather than attention.

        Only `PERFORMED` qualifies. `SKIPPED` and `NOT_PERFORMED` do not, and they
        are kept apart above so the person being asked to confirm can see WHICH.
        """
        return self.outcome is PassOutcome.PERFORMED


def is_protected(finding: ReviewFinding) -> bool:
    """Whether this finding's subject is one the filter may not remove.

    Reads the judgement, the category and the rule — a model states its subject in
    prose, and the category is the only structured hint it gives. Case-folded,
    substring: `concurren` catches concurrency and concurrent alike, and a veto
    that missed a word form would be a veto in name only.
    """
    haystack = " ".join(
        (finding.judgement, finding.category, finding.rule, finding.reasoning),
    ).casefold()
    return any(subject in haystack for subject in PROTECTED_SUBJECTS)


def apply_second_pass(
    findings: Sequence[ReviewFinding],
    *,
    verdict: SecondPassVerdict | None,
) -> tuple[tuple[ReviewFinding, ...], SecondPassReport]:
    """Remove the findings something demonstrates are wrong, and say what happened.

    ``verdict`` is ``None`` when no judge is configured — a different fact from a
    judge that answered unreadably, and both are different from a judge that
    answered "nothing to remove". Only the last lets a run be published without a
    person confirming each comment; `may_publish_unconfirmed` is that rule.

    The order is the design's, and each step exists because the one before it
    would otherwise decide the case::

        protected subject   -> keep, whatever the grounds say
        low value           -> never a ground at all (see below)
        ground A            -> read from the anchoring state, needs no verdict
        ground B            -> read from the model's verdict, absent without one
        otherwise           -> keep

    "Low value is not incorrectness" appears as an ABSENCE rather than a step:
    `severity` is not read here at all. A filter that removed trivia would be
    deciding what deserves a person's attention, which is the reader's job; this
    one removes only what is demonstrably wrong. Stated because a reader looking
    for the design's second step will not otherwise find it.
    """
    # What a JUDGED part refuted stands even when another part could not be judged: the
    # judgement was made. A whole-pass refusal carries no refutations (the verdict refuses
    # that shape), so this is empty whenever nobody judged anything.
    refuted = verdict.refuted if verdict is not None else frozenset()

    kept: list[ReviewFinding] = []
    by_ground: dict[Ground, int] = {}
    protected = 0

    for index, finding in enumerate(findings):
        ground = _ground_for(finding, index=index, refuted=refuted)
        if ground is None:
            kept.append(finding)
            continue
        if is_protected(finding):
            # The veto outranks every ground, so it is consulted only where a
            # ground WOULD have removed the finding — otherwise `protected` would
            # count findings nothing threatened and stop meaning anything.
            protected += 1
            kept.append(finding)
            continue
        by_ground[ground] = by_ground.get(ground, 0) + 1

    outcome, reason = _model_half(verdict, total=len(findings))
    return tuple(kept), SecondPassReport(
        outcome=outcome,
        reason=reason,
        dropped_mechanically=by_ground.get(Ground.NOT_IN_THE_CHANGE, 0),
        # ABSENT, not zero, whenever the model produced no verdict. This is the
        # one field a publisher reads as "was this checked", and a `0` here would
        # answer yes for a run nothing checked.
        dropped_by_model=(
            by_ground.get(Ground.REFUTED_BY_A_LINE, 0)
            if outcome is PassOutcome.PERFORMED else None
        ),
        by_ground=by_ground,
        protected=protected,
    )


#: The stamps a stored finding may carry that say the second pass did NOT confirm it (ADR-170).
#:
#: ``not_performed`` — the pass was asked and did not answer. ``""`` — the finding was stored
#: before stamps existed (ADR-156, 2026-09-23), and until that day every branch run's pass came
#: back not performed (`run.py`, at `placed_against`), so an absent stamp is almost surely an
#: unconfirmed one. NOT ``skipped``: no judge on the deployment is a configuration, and judging a
#: unit again cannot change it — a line that re-judged it on every run would never converge.
#:
#: The one definition: the reader hands it to the query as a parameter rather than restating it.
UNCONFIRMED_STAMPS: frozenset[str] = frozenset({PassOutcome.NOT_PERFORMED.value, ""})


def finding_stamps(
    verdict: SecondPassVerdict | None, *, total: int,
) -> tuple[PassOutcome, ...]:
    """What the pass did about EACH of ``total`` findings, in the order it was shown them (ADR-170).

    Per FINDING, where `_model_half` answers for the RUN. The two differ exactly on a partial pass:
    the run is not vouched for — some comments stand unchecked — but a comment a judged part kept
    WAS checked, and saying otherwise would send its unit back to the reviewer for nothing, since a
    stored verdict with an unconfirmed finding is not reused.
    """
    if verdict is None:
        return (PassOutcome.SKIPPED,) * total
    if verdict.unreadable_reason and not verdict.unchecked:
        return (PassOutcome.NOT_PERFORMED,) * total
    return tuple(
        PassOutcome.NOT_PERFORMED if index in verdict.unchecked else PassOutcome.PERFORMED
        for index in range(total)
    )


def _model_half(
    verdict: SecondPassVerdict | None, *, total: int,
) -> tuple[PassOutcome, str]:
    """Whether the MODEL's half of the pass happened, and why not when it did not.

    Three answers, never two. A judge nobody asked is a configuration an operator
    fixes; a judge that answered nothing is a fault somebody investigates. One
    value for both sends half the readers to the wrong system.

    A pass that judged PART of the run is NOT_PERFORMED too — it did not vouch for the run,
    and "performed" is what lets a run publish unconfirmed — with a reason that counts what
    stands unchecked, so the person asked to confirm knows how much was checked.
    """
    if verdict is None:
        return PassOutcome.SKIPPED, (
            "no second-pass judge is configured on this deployment, so no finding "
            "was checked against the change a second time"
        )
    if verdict.unchecked:
        return PassOutcome.NOT_PERFORMED, (
            f"the second pass could check only part of this run: {len(verdict.unchecked)} "
            f"of the {total} finding(s) stand unchecked by it, and the ones it checked were "
            f"filtered: {verdict.unreadable_reason}"
        )
    if verdict.unreadable_reason:
        return PassOutcome.NOT_PERFORMED, (
            "the second pass was asked and did not answer, so every finding stands "
            f"unchecked by it: {verdict.unreadable_reason}"
        )
    return PassOutcome.PERFORMED, ""


def _ground_for(
    finding: ReviewFinding, *, index: int, refuted: frozenset[int],
) -> Ground | None:
    """The one ground that removes this finding, or ``None`` to keep it.

    Ground A is `NOT_IN_DIFF` and NOTHING ELSE. The other three unplaceable causes
    say the opposite of what this ground claims — the code is in the change but in
    several files; the code is on the removed side, which makes the finding
    probably right; the file never reached the reviewer, so nothing about it was
    checked — and a filter keyed on "has no place" would take all four.

    ``refuted`` is EMPTY whenever there was no verdict, so ground B cannot fire on
    a judgement nobody made. That is the design's forbidden state, closed by
    construction rather than by a check somebody has to remember.
    """
    if finding.unplaceable is Unplaceable.NOT_IN_DIFF:
        return Ground.NOT_IN_THE_CHANGE
    if index in refuted:
        return Ground.REFUTED_BY_A_LINE
    return None


__all__ = [
    "PROTECTED_SUBJECTS",
    "UNCONFIRMED_STAMPS",
    "Ground",
    "PassOutcome",
    "SecondPassReport",
    "SecondPassVerdict",
    "apply_second_pass",
    "finding_stamps",
    "is_protected",
]
