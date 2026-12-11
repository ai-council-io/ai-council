"""The three top-level properties nothing else pins, and what they cannot show.

The plan's five properties are what make "unbounded" a property rather than a
claim. Three of them are already held elsewhere and are not repeated here::

    resumable and monotonic   test_an_interrupted_run_keeps_what_it_did
    nothing checked twice     test_one_file_of_a_thousand_costs_one_check
    input identity            test_one_moved_input_stales_exactly_the_units_...

What remains has no home, and each is a property no single-outcome test reaches:

* **refusing to reuse is WHOLE, never partial** — asserted structurally, because
  the interesting failure is a future field, not today's behaviour;
* **units do not influence one another IN THE LEDGER** — the population test
  covers the fingerprint; recording an outcome is the other half;
* **the report is complete at EVERY moment**, not at one convenient one.

**What none of this shows, stated here rather than left to be assumed.** There is
no run: no storage, no parallelism, no model call. "A checked unit is a stored
result rather than a line in a log that dies with the process" is half provable
today — the outcome is a VALUE in a ledger that finalises identically twice — and
the half that matters, that it OUTLIVES the process, needs the writer of step 5.
Nothing here should be read as saying a run has been exercised.
"""

from __future__ import annotations

import dataclasses

import pytest
from review_service.domain.reconcile import Ledger, Outcome, ReuseDecision, decide_reuse
from review_service.domain.unit_identity import DiffFile, Fingerprint, select_units


def _ledger(count: int = 4) -> Ledger:
    return Ledger(select_units(
        [DiffFile(operation="modified", path=f"src/f{i}.py") for i in range(count)]))


# --- 5. a mismatch refuses the whole unit, never part of it -----------------


def test_a_reuse_decision_has_no_partial_state() -> None:
    """Structural, because the interesting failure is an ADDITION.

    "Partially reusable" is the shape somebody reaches for when a verdict is
    expensive and one input moved — reuse the findings, re-check the rest. It
    cannot be right here: the fingerprint signs the inputs jointly, so a
    mismatch says the stored result was computed under conditions that no longer
    hold, and no part of it is known to survive. A `partial` or `confidence`
    field would let that judgement be made per caller, silently.
    """
    fields = {f.name for f in dataclasses.fields(ReuseDecision)}

    assert fields == {"reuse", "reason"}
    assert all(
        f.type in ("bool", "str")
        for f in dataclasses.fields(ReuseDecision)
    ), "a non-boolean verdict is a degree, and a degree is a partial reuse"


@pytest.mark.parametrize(
    ("label", "stored", "current"),
    [
        ("the inputs moved", "abc", Fingerprint(value="xyz")),
        ("nothing stored yet", "", Fingerprint(value="abc")),
        ("the file could not be identified", "abc",
         Fingerprint(unusable_reason="the overlay watermark is incomplete")),
    ],
)
def test_every_kind_of_mismatch_refuses_the_whole_unit(
    label: str, stored: str, current: Fingerprint,
) -> None:
    """Three different reasons, one verdict shape: `reuse is False`.

    The discriminating property is that they do NOT differ in degree — an
    implementation reusing "most of" a unit whose rules moved would satisfy every
    reason-carrying test in the suite and answer differently only here.
    """
    decision = decide_reuse(stored=stored, current=current, allow_reuse=True,
                            stored_awaits_second_pass=False)

    assert decision.reuse is False, label
    assert decision.reason, label


# --- 3. units do not influence one another ----------------------------------


def test_recording_one_unit_leaves_every_other_outstanding() -> None:
    """Independence in the LEDGER. The population test covers the fingerprint;
    this is the other half, and it is what makes parallelism a deployment choice
    rather than a design one."""
    ledger = _ledger()
    first, *rest = ledger.selected

    ledger.record(first.key, Outcome.CHECKED)

    assert set(ledger.outstanding()) == {unit.key for unit in rest}


def test_one_unit_failing_does_not_change_another_s_outcome() -> None:
    """The discriminating input against a shared-state implementation: a run that
    aborted its remaining units on the first failure would satisfy every
    single-unit test and quietly make coverage depend on ORDER."""
    ledger = _ledger(3)
    keys = [unit.key for unit in ledger.selected]
    ledger.record(keys[0], Outcome.FAILED, reason="the model refused")
    ledger.record(keys[1], Outcome.CHECKED)
    ledger.record(keys[2], Outcome.REUSED)

    coverage = ledger.finalise(reach=None)

    assert (coverage.failed, coverage.checked, coverage.reused) == (1, 1, 1)


def test_the_order_units_are_recorded_in_does_not_change_the_report() -> None:
    """Independence stated as the property a reader checks: two runs that did the
    same work in different orders must be indistinguishable in the report."""
    forwards = _ledger(3)
    for unit in forwards.selected:
        forwards.record(unit.key, Outcome.CHECKED)

    backwards = _ledger(3)
    for unit in reversed(backwards.selected):
        backwards.record(unit.key, Outcome.CHECKED)

    assert forwards.finalise(reach=None) == backwards.finalise(reach=None)


# --- 4. the report is complete at EVERY moment ------------------------------


@pytest.mark.parametrize("recorded", [0, 1, 2, 3, 4])
def test_the_buckets_account_for_everything_at_every_point(recorded: int) -> None:
    """Not "at the end" — at every point, including before anything was recorded.

    A report that only balances once the run is done is exactly what a resumable
    run cannot have: the reader asks mid-flight, and an answer that does not add
    up is worse than no answer, because it looks like one.
    """
    ledger = _ledger()
    for unit in ledger.selected[:recorded]:
        ledger.record(unit.key, Outcome.CHECKED)

    coverage = ledger.finalise(reach=None)
    total = coverage.reused + coverage.checked + coverage.failed + coverage.waived

    assert total == coverage.selected == 4
    assert coverage.checked == recorded
    assert coverage.failed == 4 - recorded, (
        "what nobody recorded is not missing from the report — it is failed, "
        "because a truncated run and a complete one must not read alike"
    )


def test_asking_mid_flight_does_not_end_the_run() -> None:
    """The control for the test above, and the reason `finalise` may be called at
    all: an implementation that closed the ledger on the first report would make
    every intermediate answer the last one."""
    ledger = _ledger(2)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)

    mid = ledger.finalise(reach=None)
    ledger.record(ledger.selected[1].key, Outcome.CHECKED)
    end = ledger.finalise(reach=None)

    assert (mid.checked, mid.failed) == (1, 1)
    assert (end.checked, end.failed) == (2, 0)
