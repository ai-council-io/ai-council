"""An activity scheduled by name across a task-queue boundary takes ONE object.

The orchestrator schedules other workers' activities by name on purpose — importing their
modules would drag their dependencies into its image, and a cross-service Python import is
green in the monorepo venv and absent in the container (audit AF-60). The price is that the
orchestrator cannot see the signature, so the wire format is whatever both sides happen to
believe. With a flat positional ``args=[...]`` list, the LENGTH of that list is the format,
and adding a parameter changes it silently on one side.

Observed live, orchestrator rebuilt and analysis-worker not:

    run_branch_overlay_analysis() takes from 8 to 9 positional arguments but 11 were given

The same class had already been paid for twice on the scan queue before ``SonarScanInput``
was introduced. Its module docstring draws the conclusion this gate enforces: *a rule that
has to be remembered on every future parameter is not a fix.* One object, and a field with a
default is a backward-compatible change.

## What counts as a violation

More than one payload — and also an argument list this gate CANNOT count, because a computed
list is the shape that hid the worst instance: ``analyze_project`` built ``analysis_args`` in
a per-mode branch, so ``run_full_analysis`` was dispatched with seven arguments from one call
site and six from another, and nothing anywhere could see that the two disagreed. A gate that
skipped what it could not count would have gone green on exactly that.

## What it deliberately does not check

Activities on the workflow's OWN queue. Those are passed by reference, so the signature is
checked when the orchestrator's own image imports them, and both halves ship together.

## Where the predicate lives, and what a second copy of it cost

Finding the dispatches is in ``_dispatch_roster``, shared with the gate that asks whether the
payload declares a contract version. It was inlined here until AF-254, and the copy was
**wrong**: it treated the out-of-band helper as taking the queue first, so a positional
dispatch through the helper had its first payload counted as part of the activity name. Such
a call reported one payload fewer than it sends — and a two-payload positional dispatch, the
exact defect this gate exists to catch, would have read as one and passed.
"""

from __future__ import annotations

from tests.unit.test_orchestrator._dispatch_roster import UNCOUNTABLE, all_dispatches


def test_the_roster_is_not_empty() -> None:
    """A gate over an empty roster is a green test that checks nothing."""
    assert all_dispatches(), (
        "no cross-queue dispatch was recognised — the call shape this gate matches on has "
        "drifted, and it is now checking nothing"
    )


def test_the_roster_sees_both_dispatch_forms() -> None:
    """Derived, not enumerated: a typo in either branch of the predicate says so here.

    The raw ``execute_activity(..., task_queue=…)`` and the out-of-band helper are two
    different AST shapes, and the earlier version of this predicate saw only the first.
    """
    sources = {d.module for d in all_dispatches()}
    assert len(sources) >= 4, (
        f"only {sorted(sources)} contain a cross-queue dispatch — too few for the predicate "
        "to be matching both forms"
    )


def test_every_cross_queue_dispatch_carries_one_payload() -> None:
    violations = [
        f"{d} sends "
        + ("an argument list built elsewhere" if d.count == UNCOUNTABLE else f"{d.count} payloads")
        for d in all_dispatches()
        if d.count == UNCOUNTABLE or d.count > 1
    ]
    assert not violations, (
        "these dispatches cross a task-queue boundary with more than one payload, so the "
        "length of the argument list IS the wire format and the next parameter breaks a "
        "worker one deploy behind:\n  "
        + "\n  ".join(violations)
        + "\nPass one versioned contract object instead — see "
        "`ai_council_shared.analysis_contract` and `source_scan.ScanUnitInput`."
    )
