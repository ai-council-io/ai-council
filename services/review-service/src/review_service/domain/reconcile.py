"""Reconciliation: what a review run covered, and what it did not.

A run is a reconciliation of a line's review STATE against its current diff, not
a pass over the diff. That is what makes the cost proportional to what changed
rather than to the size of the change — and it only holds if the accounting
cannot quietly lose a unit.

Five buckets, and the first is the denominator::

    selected  =  reused  ⊎  checked  ⊎  failed  ⊎  waived

The disjoint union is the mechanism, not bookkeeping. A unit nobody reached has
to land somewhere, and :meth:`Ledger.finalise` puts it in ``failed`` with a
reason. Without that sweep a truncated run and a complete one produce the same
report, and "we stopped early" becomes indistinguishable from "there was nothing
more to do".

**This module has no caller yet.** It is built before the first model run on
purpose: reconciliation written afterwards is designed around the model and
inherits its ceiling, whereas built first it makes calling a model ONE OUTCOME
for a unit rather than the point of the run.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from review_service.domain.unit_identity import Fingerprint, ReviewUnit, UnitKey

#: Reason recorded for a unit the run never reached and did not explain.
_NOT_REACHED = "the run ended before this unit was reviewed"

#: Why a run over caller-supplied material reports no coverage — source I4.
#:
#: A denominator exists because the file list arrives from OUTSIDE the thing being
#: measured: `git` on a tree Council can read, a clone Council resolved, a hook's
#: `numstat` the patch is checked against. When the caller composes the list, the
#: list and the measurement have one author and coverage measures itself.
#:
#: Stated as one constant because two readers ask this from opposite sides — the
#: run declares it, the report renders it — and one question answered in two
#: places drifts with no symptom.
SUPPLIED_LIST_HAS_NO_DENOMINATOR = (
    "the caller supplied this file list, so there is nothing to measure the "
    "review against: the product cannot know what the diff left out"
)

#: The verdict of a run whose coverage is not a number.
#:
#: A third value beside `covered` and `partial` rather than a flag alongside them.
#: A flag is a field a renderer can drop — this repository has lost four across
#: one hop — and a dropped flag leaves `covered` standing alone, which is the one
#: claim a supplied list may never support.
UNMEASURABLE = "unmeasurable"


class Outcome(StrEnum):
    """What became of one selected unit. Every unit gets exactly one.

    ``REUSED`` and ``CHECKED`` both mean reviewed — the first without calling a
    model, the second with. ``FAILED`` and ``WAIVED`` both mean NOT reviewed, and
    are kept apart because only one of them is a decision::

        FAILED   we tried, or never got to it. Somebody may want to look.
        WAIVED   we deliberately did not review this, and said why.
    """

    REUSED = "reused"
    CHECKED = "checked"
    FAILED = "failed"
    WAIVED = "waived"


#: Outcomes that mean the unit was NOT reviewed, and therefore owe a reason.
_NEEDS_REASON = frozenset({Outcome.FAILED, Outcome.WAIVED})

#: Outcomes that mean the unit WAS reviewed — DERIVED, never listed again.
#:
#: The two sets answer one question from opposite sides, and persistence reads
#: this one to decide whether a result may be offered to a later run. Written out
#: twice they would drift on the first new outcome, and the drift is invisible:
#: each list looks right on its own, and the only symptom is a unit nobody
#: reviewed coming back as reused.
REVIEWED_OUTCOMES = frozenset(Outcome) - _NEEDS_REASON


@dataclass(frozen=True)
class ReuseDecision:
    """Whether a stored result still applies, and — when it does not — why not.

    ``reason`` is always set on a refusal. "Not reused" alone collapses four
    different situations into one number: a deliberate policy, a first run, a
    genuine change, and a unit nobody could identify. Only the last is a defect,
    and a report that cannot tell them apart cannot say so.
    """

    reuse: bool
    reason: str = ""


#: Why a stored verdict is judged again although nothing it was computed from moved (ADR-170):
#: a finding it raised is not confirmed by the second pass (`UNCONFIRMED_STAMPS`), so the verdict
#: is not final. Measured on the stand 2026-09-27: a PROJ-10387 finding whose pass ran into the
#: model's weekly limit stayed `not_performed` through a full re-run, because its unit was reused.
UNCONFIRMED_BY_SECOND_PASS = "a finding it raised was never confirmed by the second pass"


def decide_reuse(
    *, stored: str, current: Fingerprint, allow_reuse: bool, stored_awaits_second_pass: bool,
) -> ReuseDecision:
    """May this run reuse the stored result for a unit?

    ``allow_reuse`` is keyword-only and has NO DEFAULT, following
    ``visibility.scope_for_read(..., apply_branch_scope)``. A new call site
    cannot reach this function without answering the question, and answering
    ``False`` leaves a named reason in the decision rather than silence.
    ``stored_awaits_second_pass`` has no default for the same reason: whether the
    stored verdict is FINAL is a fact about the store, and a caller that cannot
    say must not be taken as saying yes.

    The order of the checks is the order a reader wants the cause in: policy
    first (it explains every unit at once), then identity (a defect), then the
    two ordinary answers, and last the verdict that is not final — it matters
    only when everything else says the stored result still applies.

    The reasons are sentences a PERSON reads (`Coverage.rechecked_because` reaches the review
    page), so they name what a person sees: a unit of review is one changed file
    (`unit_identity`), and the page says "file" (ADR-159).
    """
    if not allow_reuse:
        return ReuseDecision(reuse=False, reason="reuse was not requested for this run")
    if current.unusable_reason:
        return ReuseDecision(
            reuse=False,
            reason=f"the file could not be identified: {current.unusable_reason}",
        )
    if not stored:
        return ReuseDecision(reuse=False, reason="no stored result for this file")
    if stored != current.value:
        return ReuseDecision(
            reuse=False,
            reason="the stored result was computed from different inputs",
        )
    if stored_awaits_second_pass:
        return ReuseDecision(reuse=False, reason=UNCONFIRMED_BY_SECOND_PASS)
    return ReuseDecision(reuse=True)


@dataclass(frozen=True)
class RuleReach:
    """How many selected units the run actually had RULES to judge against.

    Coverage says how much of the diff was looked at. It says nothing about what
    it was looked at FOR, and the two come apart completely: `RuleSet.rules == ()`
    is a legitimate answer ("no rule binds to this path"), it resolves into a
    perfectly good fingerprint, and the unit is then stored as reviewed. So a run
    over an EMPTY rulebook produces coverage that prints byte-identically to a run
    that checked everything and found nothing — the strongest claim this service
    makes, over a search that could not have found anything.

    Not hypothetical. Measured on the live install 2026-09-02, whole deployment::

        MATCH (c:Convention) WHERE c.deleted_at IS NULL AND c.enabled = 'true'
        RETURN coalesce(c.audience,'<unset>'), count(*)
        -> authoring 435 · review audience ABSENT ENTIRELY

    Every review run today is a run against zero rules.

    **Three buckets, because two would fold a fault into a configuration.**
    `without_rules` is the project not having written review rules — legitimate,
    and the number this type exists to surface. `unknown` is the rule set failing
    to read, or a path with no entry: that is a fault, and the unit carries a
    REFUSED fingerprint so it is re-reviewed rather than stored. Reporting them
    as one number makes "0 of 10 had rules" mean either, with nothing to say
    which.

    The three sum to the run's ``selected`` — asserted where it is built, not
    assumed here.
    """

    with_rules: int
    without_rules: int
    unknown: int

    #: Units whose file does not exist on the BASE, so no entity-scope rule could
    #: ever have bound to one — measured, and ORTHOGONAL to the three above.
    #:
    #: **Not a fourth bucket, and the difference decides whether this number is
    #: readable at all.** The three answer "did this unit have rules" and sum to
    #: `selected`. This answers a different question — "could an entity rule have
    #: REACHED this unit" — and a unit can be `with_rules` and still be counted
    #: here, because project-scope rules reach every file by construction while
    #: entity-scope rules bind to nodes of the base graph.
    #:
    #: Why the silence it replaces is the expensive kind: a file created on this
    #: branch has no base node, so its entity rules simply do not appear, and the
    #: run reports `with_rules` over a rulebook part of which was never reachable.
    #: "No entity rule applied because the file is new" then reads as "the project
    #: has no rule for this" — the same inversion this whole type exists against.
    #:
    #: Two MEASURED shares on this repository (tracker block V2): ~29.4% of changed
    #: files are new, and ~32.7% of rules are entity-only. Their product — ~9.6% of
    #: changed files silently missing at least one applicable rule, 14 of 21 of them
    #: `must` — is an ESTIMATE under an assumption of independence, not a third
    #: measurement. Cite it as one, or the next reader inherits a number whose
    #: falsifying input nobody can name.
    #:
    #: **A LOWER bound, said plainly.** It is derived from what the run already
    #: holds — a file added on this branch, or the new side of a rename — and it
    #: cannot see a file that IS on the base but was never analysed. Naming that
    #: population needs a question to the graph, which is the deferred second
    #: mechanism (ADR-061 B5.3.b) this deliberately does not build.
    entity_rules_could_not_bind: int = 0

    @property
    def total(self) -> int:
        """The selection this reach was measured over.

        The THREE buckets only. `entity_rules_could_not_bind` is orthogonal and
        must not join this sum — adding it would double-count every new file and
        break the equality this number exists to let a reader check.
        """
        return self.with_rules + self.without_rules + self.unknown


@dataclass(frozen=True)
class Coverage:
    """What a finalised run covered. Comparable, so two readers agree.

    ``rate`` is ``None`` rather than ``0.0`` over an empty denominator: a rate
    over nothing is not a small number, it is not a number, and a zero there
    reads as "covered nothing" when the truth is "there was nothing to cover".
    """

    selected: int
    reused: int
    checked: int
    failed: int
    waived: int
    verdict: str
    reasons: Mapping[str, int]

    #: What the run had to judge AGAINST, or ``None`` when it did not record it.
    #:
    #: ``None`` is a fourth state on top of :class:`RuleReach`'s three: an older
    #: stored result, or a producer predating the field. It is not a measurement,
    #: and folding it into "no rules" would report a missing record as a finding
    #: about the project.
    rule_reach: RuleReach | None = None

    #: Why this run's coverage is not a number at all. Empty when it is one.
    #:
    #: A THIRD state on `rate`, and it has to be told apart from the second by
    #: something other than `rate` itself: an empty selection and a supplied file
    #: list both end in `None`, and they say opposite things — "there was nothing
    #: to review" against "we cannot know what there was to review".
    unmeasurable_reason: str = ""

    #: The commit whose tree the reviewer judged, and the model that judged it (ADR-160).
    #:
    #: EMPTY when not recorded, and that covers two situations a reader must not be
    #: told apart from each other as facts: a stored run from before the fields
    #: existed, and a run that judged no commit at all — the pre-commit road reviews
    #: an uncommitted diff over the caller's base, and naming that base here would
    #: claim a commit was reviewed that was not. Both mean "cannot say which commit",
    #: and a reader asking "is this review of the current head?" must answer that it
    #: cannot tell.
    reviewed_sha: str = ""
    reviewer_model: str = ""

    #: Where the reviewed change STARTS, and the commit that merged it, when it was merged
    #: (ADR-169). On the branch road a review judges the branch's OWN change — from where it
    #: left its base line, not from that line's moving tip, which would count every commit the
    #: base gained since as this branch's work — so ``reviewed_from_sha..reviewed_sha`` is the
    #: change a person reads, and for a merged branch ``merged_in_sha`` is the merge commit
    #: whose first parent that change was measured against: the change as its merge request
    #: carried it. EMPTY when not recorded — a run stored before these existed, and every road
    #: that measures no range of its own (a caller's diff).
    reviewed_from_sha: str = ""
    merged_in_sha: str = ""

    #: Who ANSWERED, per the host worker's endpoint (ADR-166): for each model it named,
    #: how many of the units in force (checked and reused) its answer covers.
    #:
    #: A tri-state, and the three must read apart:
    #:
    #: * ``{}`` — nobody named a model: verdicts stored before contract v9, or an endpoint
    #:   that names none. NOT "the chosen model answered";
    #: * only `reviewer_model` as a key — the chosen model answered;
    #: * any other key — that model answered under `reviewer_model`'s name, which is what
    #:   a gateway mapping one id to another model looks like from here.
    #:
    #: Counted from the UNITS rather than the run's own calls, so a run that answered
    #: everything from stored verdicts still says who wrote them.
    answered_by: Mapping[str, int] = field(default_factory=dict)

    #: Why the units this run did NOT reuse were judged instead, counted per reason — the
    #: reasons `decide_reuse` names ("no stored result for this file", "a finding it raised was
    #: never confirmed by the second pass", …). It explains the gap between `reused` and
    #: `selected`, so it lives beside them: the page reads the line's STORED coverage, and a
    #: reason that crossed only on the run's own answer never reached a person (ADR-170).
    #:
    #: ``{}`` means one of two things, told apart by the counts beside it: every unit was reused
    #: (``reused == selected``), or the record predates this field. Only the line road records
    #: it — a supplied diff can reuse nothing by construction, and one reason repeated on every
    #: unit would explain nothing.
    rechecked_because: Mapping[str, int] = field(default_factory=dict)

    @property
    def rate(self) -> float | None:
        """Share of selected units that were REVIEWED — reused or checked.

        Waived units count against it deliberately: a unit nobody looked at is
        not covered, however good the reason. The reason travels beside the
        number so a reader can judge; folding it into the numerator would hide
        exactly the thing they are judging.

        **Absent under `unmeasurable_reason` even though the division succeeds**,
        and that is the whole point rather than an oversight. Both halves are
        known — the run did the reviewing and built the units — so the quotient
        is arithmetically fine and semantically empty: what a reader takes from a
        coverage rate is how much of THE CHANGE was reviewed, and under a supplied
        list nothing relates the denominator to the change. Publishing it would
        answer a question nobody asked with a number everybody misreads, and for
        this source no later run can refute it, because a denominator will never
        exist.
        """
        if self.unmeasurable_reason:
            return None
        if self.selected == 0:
            return None
        return (self.reused + self.checked) / self.selected


class Ledger:
    """The accounting for one run over one selection.

    Mutable on purpose: a run records outcomes as it goes, so an interruption
    leaves behind what was actually done rather than nothing. :meth:`finalise`
    only READS — calling it twice gives the same answer, and calling it early
    does not end the run.
    """

    def __init__(self, selected: Sequence[ReviewUnit]) -> None:
        self.selected: tuple[ReviewUnit, ...] = tuple(selected)
        self._outcomes: dict[UnitKey, tuple[Outcome, str]] = {}
        #: Who answered each unit, in the endpoint's words (ADR-166) — kept apart from
        #: the outcome because only a reviewed unit's answer counts, and a unit nobody
        #: named has no entry rather than an empty one.
        self._answered_as: dict[UnitKey, str] = {}
        self._keys: frozenset[UnitKey] = frozenset(u.key for u in self.selected)

    def record(
        self, key: UnitKey, outcome: Outcome, *, reason: str = "", answered_as: str = "",
    ) -> None:
        """Assign one selected unit its outcome, and who answered it when that is known.

        Refuses a key outside the selection, because the buckets would then sum
        to more than the denominator — the invariant read backwards. Refuses a
        second outcome for one unit for the same reason.

        Refuses ``FAILED`` or ``WAIVED`` without a reason: both mean the unit was
        not reviewed, and an unexplained one is indistinguishable from a unit
        that was silently skipped.
        """
        if key not in self._keys:
            raise ValueError(f"{key.token()} was not selected for this run")
        if key in self._outcomes:
            raise ValueError(f"{key.token()} already has an outcome")
        if outcome in _NEEDS_REASON and not reason.strip():
            raise ValueError(
                f"{outcome} needs a reason — it means the unit was not reviewed",
            )
        self._outcomes[key] = (outcome, reason)
        if answered_as.strip():
            self._answered_as[key] = answered_as.strip()

    def answered_as_of(self, key: UnitKey) -> str:
        """Who answered this unit, or ``""`` when nobody named a model."""
        return self._answered_as.get(key, "")

    def results(self) -> tuple[tuple[UnitKey, Outcome, str], ...]:
        """Every recorded outcome, in selection order, for whoever stores them.

        Exposed so persistence reads the run's outcomes from the RUN rather than
        from a map the caller kept alongside. Two collections describing one set
        of units diverge — and the divergence has no symptom until a unit that
        failed is stored as reviewed and comes back reused.

        Units with no outcome yet are absent, not swept: sweeping is
        :meth:`finalise`'s job and belongs to the report, not to what is stored.
        A unit the run never reached has no result to keep.
        """
        return tuple(
            (unit.key, *self._outcomes[unit.key])
            for unit in self.selected
            if unit.key in self._outcomes
        )

    def outstanding(self) -> tuple[UnitKey, ...]:
        """Selected units with no outcome yet, in selection order.

        Exposed so a run can report progress, or decide whether it has budget for
        another unit, without finalising — finalising early and continuing would
        make the sweep below fire on units still in flight.
        """
        return tuple(u.key for u in self.selected if u.key not in self._outcomes)

    def finalise(
        self,
        *,
        reach: RuleReach | None,
        truncated: str = "",
        unmeasurable: str = "",
    ) -> Coverage:
        """The run's coverage, with every unreached unit swept into ``failed``.

        ``truncated`` names WHY the run stopped — a time budget, an operator, a
        crash upstream — and becomes the reason class on the swept units. It is
        not a separate verdict: truncation is partial COVERAGE, and the findings
        the run did produce stay real.

        ``unmeasurable`` names why this run's coverage is not a number — today
        only one thing does that, a file list the caller composed. It is NOT a
        reason class on the units: every unit here was really selected and really
        reviewed, and what is unknown is whether the selection is the change.

        The verdict is ``covered`` only when nothing failed. Waived units do not
        spoil it — they were a decision — but they do not count as reviewed
        either, which is why :attr:`Coverage.rate` and the verdict answer
        different questions.

        **``unmeasurable`` outranks ``partial``, and the cost is named here
        because this is where it is paid.** The verdict answers one question —
        what share of the change was reviewed — and under a supplied list no
        answer of that kind exists, including "some of it". So a supplied run that
        also lost a group reports ``unmeasurable`` and the WORD stops saying that
        something failed. Nothing a reader acts on is lost: ``failed`` counts it
        and ``reasons`` names it, in this same object. Should that ever stop being
        true, the fold is no longer safe and the verdict needs a second axis.
        """
        reasons: Counter[str] = Counter()
        tally: Counter[Outcome] = Counter()
        answered_by: Counter[str] = Counter()

        for key, (outcome, reason) in self._outcomes.items():
            tally[outcome] += 1
            if reason.strip():
                reasons[reason] += 1
            # Only a REVIEWED unit's answer is one somebody gave about it.
            if outcome in REVIEWED_OUTCOMES and key in self._answered_as:
                answered_by[self._answered_as[key]] += 1

        swept_reason = truncated.strip() or _NOT_REACHED
        for _key in self.outstanding():
            tally[Outcome.FAILED] += 1
            reasons[swept_reason] += 1

        failed = tally[Outcome.FAILED]
        return Coverage(
            selected=len(self.selected),
            reused=tally[Outcome.REUSED],
            checked=tally[Outcome.CHECKED],
            failed=failed,
            waived=tally[Outcome.WAIVED],
            verdict=(
                UNMEASURABLE if unmeasurable
                else "covered" if failed == 0
                else "partial"
            ),
            reasons=dict(reasons),
            rule_reach=reach,
            unmeasurable_reason=unmeasurable,
            answered_by=dict(answered_by),
        )
