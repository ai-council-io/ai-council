"""A run reports what it covered, and cannot silently cover less than it claims.

Five buckets, and the first is the denominator::

    selected  =  reused  ⊎  checked  ⊎  failed  ⊎  waived

The disjoint union is the whole mechanism. A unit that was never reached has to
land SOMEWHERE, and "failed, because the run stopped" is the only honest place —
dropping it would make a truncated run and a complete one produce the same
report, which is exactly the shape this project keeps paying for.

Several tests below assert what happens to a unit NOBODY recorded, because the
tempting implementation counts only what it was told about, and on the happy path
the two are indistinguishable.
"""

from __future__ import annotations

import inspect

import pytest
from review_service.domain.reconcile import Ledger, Outcome, decide_reuse
from review_service.domain.unit_identity import (
    DiffFile,
    Fingerprint,
    select_units,
    unit_key,
)


def _files(count: int) -> list[DiffFile]:
    return [DiffFile(operation="modified", path=f"src/f{i}.py") for i in range(count)]


def _ledger(count: int = 3) -> Ledger:
    return Ledger(select_units(_files(count)))


# --- the denominator ---------------------------------------------------------


def test_a_rename_is_one_unit_not_two() -> None:
    """The denominator comes from the FILES of the diff, never from a flat list
    of path strings.

    The task-diff road puts BOTH sides of a rename into one flat list, on
    purpose, so the overlay can drop the old path and add the new one. Counting
    that list as the denominator inflates it by one per rename — and a refactor
    renaming a thousand files would report 50% coverage while covering all of it.
    """
    renamed = DiffFile(
        operation="modified", path="src/new.py", previous_path="src/old.py")
    units = select_units([renamed])
    assert len(units) == 1
    assert units[0].key.path == "src/new.py"
    assert units[0].previous_path == "src/old.py"


def test_selected_is_the_denominator_and_nothing_else() -> None:
    assert _ledger(4).finalise(reach=None).selected == 4


def test_units_selected_from_one_diff_are_unique() -> None:
    """Two units with one key would break the union silently: the second
    `record` would raise, and the RUN would look broken rather than the input."""
    duplicated = [
        DiffFile(operation="modified", path="src/a.py"),
        DiffFile(operation="modified", path="./src/a.py"),  # same file, other spelling
    ]
    with pytest.raises(ValueError, match="twice"):
        select_units(duplicated)


# --- the disjoint union ------------------------------------------------------


def test_the_buckets_sum_to_selected_on_a_complete_run() -> None:
    ledger = _ledger(3)
    keys = [u.key for u in ledger.selected]
    ledger.record(keys[0], Outcome.REUSED)
    ledger.record(keys[1], Outcome.CHECKED)
    ledger.record(keys[2], Outcome.WAIVED, reason="generated file")

    coverage = ledger.finalise(reach=None)
    assert (coverage.reused, coverage.checked, coverage.failed, coverage.waived) == (
        1, 1, 0, 1)
    assert (coverage.reused + coverage.checked + coverage.failed
            + coverage.waived) == coverage.selected
    assert coverage.verdict == "covered"


def test_a_unit_nobody_recorded_is_swept_into_failed() -> None:
    """The discriminating input, and the reason `finalise` exists.

    An implementation reporting only what it was told gives the same answer as
    this one on a complete run. It differs HERE — by calling a truncated run
    clean.
    """
    ledger = _ledger(3)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)

    coverage = ledger.finalise(reach=None)
    assert (coverage.checked, coverage.failed) == (1, 2)
    assert coverage.verdict == "partial"
    assert (coverage.reused + coverage.checked + coverage.failed
            + coverage.waived) == 3


def test_a_swept_unit_carries_a_reason_class() -> None:
    """"Not covered" with no reason sends the reader to the logs, which is the
    one place a report exists to save them from."""
    coverage = _ledger(2).finalise(reach=None)
    assert coverage.reasons, "a failed bucket with no reasons explains nothing"
    assert sum(coverage.reasons.values()) == coverage.failed


# --- truncation counts AGAINST coverage -------------------------------------


def test_truncation_is_partial_coverage_and_names_itself() -> None:
    ledger = _ledger(3)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)

    coverage = ledger.finalise(reach=None, truncated="the run's time budget was exhausted")
    assert coverage.verdict == "partial"
    assert coverage.failed == 2
    assert "time budget" in " ".join(coverage.reasons)


def test_a_truncated_run_keeps_what_it_did_produce() -> None:
    """Truncation is partial COVERAGE, not a crashed run — the findings it did
    produce are real and must not be discarded with the verdict."""
    ledger = _ledger(2)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    assert ledger.finalise(reach=None, truncated="stopped by the operator").checked == 1


def test_a_complete_run_is_never_reported_as_partial() -> None:
    """The positive control for every truncation test above.

    An implementation that always answered "partial" would satisfy all of them
    and be useless. This is the row that notices.
    """
    ledger = _ledger(2)
    for unit in ledger.selected:
        ledger.record(unit.key, Outcome.CHECKED)
    assert ledger.finalise(reach=None).verdict == "covered"


# --- outcomes that mean "not reviewed" must say why -------------------------


@pytest.mark.parametrize("outcome", [Outcome.FAILED, Outcome.WAIVED])
def test_an_outcome_that_means_not_reviewed_needs_a_reason(outcome: Outcome) -> None:
    """A silent waive is indistinguishable from a silent skip."""
    ledger = _ledger(1)
    with pytest.raises(ValueError, match="reason"):
        ledger.record(ledger.selected[0].key, outcome)


@pytest.mark.parametrize("outcome", [Outcome.REUSED, Outcome.CHECKED])
def test_an_outcome_that_means_reviewed_needs_no_reason(outcome: Outcome) -> None:
    ledger = _ledger(1)
    ledger.record(ledger.selected[0].key, outcome)
    assert ledger.finalise(reach=None).verdict == "covered"


def test_a_unit_that_was_never_selected_is_refused() -> None:
    """Recording outside the denominator would make the buckets sum to more than
    `selected` — the invariant read backwards."""
    ledger = _ledger(1)
    with pytest.raises(ValueError, match="not selected"):
        ledger.record(unit_key("modified", "src/elsewhere.py"), Outcome.CHECKED)


def test_recording_a_unit_twice_is_refused() -> None:
    ledger = _ledger(1)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    with pytest.raises(ValueError, match="already"):
        ledger.record(ledger.selected[0].key, Outcome.REUSED)


# --- the reuse decision ------------------------------------------------------


def test_allow_reuse_is_keyword_only_and_has_no_default() -> None:
    """Follows `visibility.scope_for_read(..., apply_branch_scope)`.

    A new call site cannot reach this function without answering the question,
    and answering `False` leaves a named reason rather than silence. Asserted
    from the SIGNATURE, because that is the whole guarantee.
    """
    param = inspect.signature(decide_reuse).parameters["allow_reuse"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty


def test_a_matching_fingerprint_reuses() -> None:
    decision = decide_reuse(
        stored="abc", current=Fingerprint(value="abc"), allow_reuse=True,
        stored_awaits_second_pass=False)
    assert decision.reuse is True
    assert decision.reason == ""


@pytest.mark.parametrize(
    ("label", "kwargs", "expected_word"),
    [
        ("reuse switched off for the run",
         {"stored": "abc", "current": Fingerprint(value="abc"), "allow_reuse": False,
          "stored_awaits_second_pass": False},
         "not requested"),
        ("nothing stored for this unit",
         {"stored": "", "current": Fingerprint(value="abc"), "allow_reuse": True,
          "stored_awaits_second_pass": False},
         "no stored"),
        ("the inputs moved",
         {"stored": "abc", "current": Fingerprint(value="xyz"), "allow_reuse": True,
          "stored_awaits_second_pass": False},
         "different inputs"),
        ("the file could not be identified",
         {"stored": "abc",
          "current": Fingerprint(unusable_reason="the overlay watermark is incomplete"),
          "allow_reuse": True, "stored_awaits_second_pass": False},
         "watermark"),
        ("a finding the second pass never confirmed (ADR-170)",
         {"stored": "abc", "current": Fingerprint(value="abc"), "allow_reuse": True,
          "stored_awaits_second_pass": True},
         "second pass"),
    ],
)
def test_every_refusal_to_reuse_carries_its_own_reason(
    label: str, kwargs: dict[str, object], expected_word: str,
) -> None:
    """Five different reasons not to reuse, and the report must tell them apart.

    "Not reused" collapses a deliberate policy, a first run, a genuine change, a
    broken identity and a verdict that is not final into one number — and only the
    fourth is a defect.
    """
    decision = decide_reuse(**kwargs)  # type: ignore[arg-type]
    assert decision.reuse is False, label
    assert expected_word in decision.reason, label


def test_an_unusable_fingerprint_never_reuses_even_against_an_empty_stored() -> None:
    """`Fingerprint` never sets both fields, so a refusal carries no value — and
    a caller comparing `stored == current.value` would compare against `""`,
    making two unidentifiable units look identical to each other."""
    decision = decide_reuse(
        stored="", current=Fingerprint(unusable_reason="rules could not be read"),
        allow_reuse=True, stored_awaits_second_pass=False)
    assert decision.reuse is False
    assert "rules" in decision.reason


# --- the acceptance the whole step exists for -------------------------------


def test_one_file_of_a_thousand_costs_one_check() -> None:
    """The plan's headline: cost proportional to what CHANGED, not to the diff.

    999 units carry a stored fingerprint that still matches; one does not. A run
    that re-checked everything would satisfy every other test in this file.
    """
    ledger = Ledger(select_units(_files(1000)))
    stored = {u.key.token(): "same" for u in ledger.selected}
    stored[ledger.selected[7].key.token()] = "was-different"

    for unit in ledger.selected:
        decision = decide_reuse(
            stored=stored[unit.key.token()],
            current=Fingerprint(value="same"),
            allow_reuse=True,
            stored_awaits_second_pass=False,
        )
        if decision.reuse:
            ledger.record(unit.key, Outcome.REUSED)
        else:
            ledger.record(unit.key, Outcome.CHECKED, reason=decision.reason)

    coverage = ledger.finalise(reach=None)
    assert (coverage.reused, coverage.checked) == (999, 1)
    assert coverage.verdict == "covered"


def test_an_interrupted_run_keeps_what_it_did() -> None:
    """Two passes over one selection: the first is cut short, the second treats
    the first's results as reusable. Monotonic, not restarted."""
    first = Ledger(select_units(_files(4)))
    done = [u.key for u in first.selected[:2]]
    for key in done:
        first.record(key, Outcome.CHECKED)
    interrupted = first.finalise(reach=None, truncated="interrupted")
    assert (interrupted.verdict, interrupted.checked) == ("partial", 2)

    second = Ledger(select_units(_files(4)))
    for unit in second.selected:
        second.record(
            unit.key, Outcome.REUSED if unit.key in done else Outcome.CHECKED)
    resumed = second.finalise(reach=None)
    assert (resumed.reused, resumed.checked) == (2, 2)
    assert resumed.verdict == "covered"


# --- reporting ---------------------------------------------------------------


def test_a_ledger_over_no_units_is_covered_and_reports_no_rate() -> None:
    """An empty diff is a legitimate answer, and "0 of 0" must not render as a
    rate — the project's own rule about metrics that cannot be computed."""
    coverage = Ledger(()).finalise(reach=None)
    assert (coverage.selected, coverage.verdict) == (0, "covered")
    assert coverage.rate is None, "a rate over an empty denominator is not a number"


def test_a_rate_exists_when_there_is_something_to_divide_by() -> None:
    ledger = _ledger(4)
    for unit in ledger.selected[:3]:
        ledger.record(unit.key, Outcome.CHECKED)
    assert ledger.finalise(reach=None).rate == pytest.approx(0.75)


def test_outstanding_units_are_visible_before_finalisation() -> None:
    """A run deciding whether it has time for another unit must be able to ask
    without finalising."""
    ledger = _ledger(3)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    assert len(ledger.outstanding()) == 2
    assert ledger.selected[0].key not in ledger.outstanding()


def test_finalising_twice_gives_the_same_answer() -> None:
    """Finalisation reports; it must not mutate, or a second reader gets a
    different report from the first."""
    ledger = _ledger(3)
    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    assert ledger.finalise(reach=None) == ledger.finalise(reach=None)
