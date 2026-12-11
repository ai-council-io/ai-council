"""What this run has to do, decided before a model is asked anything.

The core of step 4. Every part it composes already existed — `select_units`,
`fingerprint`, `restore_results`, `stored_result`, `decide_reuse`, `Ledger` —
and none of them answered the run's actual question: *for each unit, is there
still work?* This module answers it, and answers it WITHOUT calling a model.

**That order is the design, not a convenience.** A reconciliation built after the
model call would be shaped around it and inherit its limit: the run becomes "a
pass the model makes", which must finish, which means it has a size beyond which
it refuses or samples. Built first, the model call becomes ONE OF THE OUTCOMES of
a unit rather than the point of the run — and a run with no outcomes left to
produce is simply a run that is already done.

## Reuse is decided per UNIT and never per run

A run does not "hit the cache" or "miss" it. Each unit is compared on its own
fingerprint against whatever is filed under its lookup paths, so a diff of fifty
thousand files where one moved costs one unit, not fifty thousand and not zero.

## Why the plan carries a REASON for every unit it did not reuse

`decide_reuse` already distinguishes four causes — policy, an unidentifiable unit,
nothing stored, and inputs that moved — and they mean different things to a person
reading a report. Collapsing them into "to check" would make "this run was asked
not to reuse anything" and "this unit's rules changed" the same sentence, and the
first explains every unit at once while the second explains one.

## What a plan is NOT allowed to do

It records `REUSED` and nothing else. `CHECKED`, `FAILED` and `WAIVED` are
outcomes of work that has not happened yet, and a planner that pre-recorded any of
them would be asserting a result it cannot have — the truncation-healing-itself-
into-completeness shape this project has already paid for once, one layer down in
`_is_storable`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from review_service.domain.persist import StoredResult, stored_result
from review_service.domain.reconcile import Ledger, Outcome, decide_reuse
from review_service.domain.unit_identity import Fingerprint, ReviewUnit, UnitKey


@dataclass(frozen=True)
class Pending:
    """A unit this run still has to do something about, and why.

    ``fingerprint`` travels because whoever runs the unit has to store the result
    under it, and re-deriving it there would be a second implementation of the
    unit's identity — the defect `RuleIdentity` exists to make impossible.

    It may be UNUSABLE. That is deliberate: a unit whose identity could not be
    computed still has to be reviewed — refusing to look at it would silently
    shrink the denominator — it simply must not have its result stored
    afterwards. `_is_storable` enforces that half at the other end, so this one
    does not need to, and duplicating the rule here is how the two would drift.
    """

    unit: ReviewUnit
    fingerprint: Fingerprint
    reason: str


@dataclass(frozen=True)
class RunPlan:
    """The run's starting state: what is already answered, and what is left.

    ``ledger`` already holds every REUSED unit, so a run interrupted immediately
    still reports what it reused rather than reporting nothing — the "complete at
    any moment" property.

    **Read that progress through `Ledger.outstanding()`, never `finalise()`.**
    Finalising sweeps every unreached unit into `failed`, which is correct at the
    END of a run and a lie in the middle of one: it would report units still in
    flight as having failed. `outstanding()` exists for exactly this, and says so
    in its own docstring. `finalise()` on a plan with no pending units is the one
    safe case, because there is nothing left for the sweep to reach.
    """

    ledger: Ledger
    pending: tuple[Pending, ...]

    @property
    def reused(self) -> int:
        return sum(1 for _, outcome, _ in self.ledger.results()
                   if outcome is Outcome.REUSED)

    @property
    def nothing_to_do(self) -> bool:
        """Whether this run has any work left.

        True on a byte-identical re-run: every unit found its own stored result
        under an identical fingerprint, so the model is never asked anything. It
        is NOT the same as an empty selection — a run over no units is also
        `True` here, and the ledger is what tells them apart.
        """
        return not self.pending


def plan_run(
    units: Sequence[ReviewUnit],
    *,
    fingerprints: Mapping[UnitKey, Fingerprint],
    stored: Mapping[str, StoredResult],
    allow_reuse: bool,
) -> RunPlan:
    """Decide, per unit, whether this run still has work.

    ``allow_reuse`` is keyword-only with NO DEFAULT, following `decide_reuse` and
    `visibility.scope_for_read`: a new call site cannot reach this function
    without answering the question, and answering ``False`` leaves a named reason
    on every unit rather than silence.

    A unit with no fingerprint in ``fingerprints`` is not skipped — it is pending
    with an unusable fingerprint carrying that as its reason. Skipping it would
    take it out of the denominator, which is the one thing the five buckets exist
    to prevent: a unit nobody looked at must be visible as such.
    """
    ledger = Ledger(units)
    pending: list[Pending] = []

    for unit in units:
        current = fingerprints.get(unit.key) or Fingerprint(
            unusable_reason="this run computed no fingerprint for the unit",
        )
        found = stored_result(stored, unit.lookup_paths())
        decision = decide_reuse(
            stored=found.fingerprint if found is not None else "",
            current=current,
            allow_reuse=allow_reuse,
            # A verdict a finding of which the second pass never confirmed is not final
            # (ADR-170): reusing it would keep that finding unconfirmed until the file changes.
            stored_awaits_second_pass=found.awaits_second_pass if found is not None else False,
        )
        if decision.reuse:
            # A reused verdict is still the one its model wrote (ADR-166): who answered
            # it travels with it, or a run that answered everything from storage would
            # name nobody for verdicts somebody wrote.
            ledger.record(
                unit.key, Outcome.REUSED,
                answered_as=found.answered_as if found is not None else "",
            )
            continue
        pending.append(Pending(
            unit=unit, fingerprint=current, reason=decision.reason,
        ))

    return RunPlan(ledger=ledger, pending=tuple(pending))
