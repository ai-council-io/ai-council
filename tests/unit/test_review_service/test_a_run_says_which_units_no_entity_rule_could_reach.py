"""The loss block V2 measured and asked to be DECLARED rather than silent.

Entity-scope conventions bind to nodes of the BASE graph. A file created on this
branch has no such node, so no entity rule can bind to it — while project-scope
rules reach every file by construction. The run therefore reports `with_rules`
over a rulebook part of which was never reachable for that file, and

    "no entity rule applied because the file is new"

becomes indistinguishable from

    "the project has no rule for this"

which is the inversion the whole reach type exists against. The tracker's own
measurement (block V2, this repository): ~29.4% of changed files are new and
~32.7% of rules are entity-only. Their PRODUCT — ~9.6% of changed files silently
missing at least one applicable rule, 14 of 21 of them `must` — is an estimate
under an assumption of independence, not a third measurement, and is cited that
way here for the same reason it is cited that way in the code.

## Why this number is not a fourth bucket, asserted rather than said

`with_rules + without_rules + unknown == selected` is the equality a reader uses
to check the three. This one answers a different question and OVERLAPS them: a
unit can be `with_rules` (project rules reached it) and still be a file no entity
rule could have bound to. So the sum is asserted to stay intact while the fourth
number is non-zero — the one input where a fourth bucket and an orthogonal count
give different answers.

## The rename, which is the case a reader misses

git reports a rename as `R` and this product maps it to ``modified``
(`git_branches`), so the OPERATION says nothing. What says it is a non-empty
`previous_path`: the NEW path is the one an entity rule would have to bind to,
and that path is not on the base either. A test that only exercised `added`
would pass on an implementation blind to every rename.
"""

from __future__ import annotations

import pytest
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.reconcile import RuleReach
from review_service.domain.run import RunReport, _absent_from_the_base, run_review
from review_service.domain.unit_identity import DiffFile, select_units

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _rules,
)


def _units(*files: DiffFile) -> tuple:
    return select_units(files)


def test_a_file_added_on_this_branch_has_no_base_node() -> None:
    (unit,) = _units(DiffFile(operation="added", path="new.py"))

    assert _absent_from_the_base(unit) is True


def test_a_renamed_file_is_caught_by_its_previous_path_not_its_operation() -> None:
    """The case the operation cannot express, and the one a naive fix misses.

    `git_branches` maps git's `R` to ``modified``. An implementation reading only
    the operation would call this file present on the base and report entity
    coverage it never had — for the new path, which is the path any entity rule
    would have to bind to.
    """
    (unit,) = _units(
        DiffFile(operation="modified", path="new/place.py", previous_path="old/place.py"),
    )

    assert unit.key.operation == "modified", (
        "the fixture stopped exercising the rename shape — git's `R` arrives as "
        "`modified`, and if that mapping changed this test proves nothing"
    )
    assert _absent_from_the_base(unit) is True


def test_an_ordinary_modified_file_is_on_the_base() -> None:
    """The control. Without it the predicate could answer True to everything."""
    (unit,) = _units(DiffFile(operation="modified", path="a.py"))

    assert _absent_from_the_base(unit) is False


@pytest.mark.parametrize("operation", ["modified", "deleted"])
def test_a_file_the_branch_did_not_create_is_not_counted(operation: str) -> None:
    (unit,) = _units(DiffFile(operation=operation, path="a.py"))

    assert _absent_from_the_base(unit) is False


# --- the arithmetic a reader checks ----------------------------------------


def test_the_three_buckets_still_sum_while_the_fourth_does_not_join_them() -> None:
    """The discriminating input for "orthogonal" against "a fourth bucket".

    Four units, every one of them reached by a project-scope rule, and two of
    them files no entity rule could bind to. A fourth BUCKET would have to take
    those two out of `with_rules`, and the sum would then miss them. An
    orthogonal count leaves the sum whole and still says the loss out loud.
    """
    reach = RuleReach(
        with_rules=4, without_rules=0, unknown=0, entity_rules_could_not_bind=2,
    )

    assert reach.total == 4, (
        "`total` absorbed the orthogonal count — the equality "
        "`reach.total == coverage.selected` is what a reader uses to check the "
        "three, and double-counting every new file breaks it"
    )
    assert reach.entity_rules_could_not_bind == 2


def test_a_reach_that_recorded_nothing_unreachable_says_zero_not_absence() -> None:
    """Zero is a MEASUREMENT here, and the default has to be the safe direction.

    Inside a reach that was recorded, `0` means this change created no file. The
    absence — "this run recorded no reach at all" — lives one level up on
    `Coverage.rule_reach`, which is optional, so it is not duplicated here.
    """
    reach = RuleReach(with_rules=1, without_rules=0, unknown=0)

    assert reach.entity_rules_could_not_bind == 0
    assert reach.total == 1


# --- the wiring: the RUN must call the predicate ----------------------------
#
# Everything above exercises the predicate and the dataclass. Neither would go
# red if `run_review` stopped consulting the predicate at all — the defect that
# ships a correct rule nobody applies. These two drive the whole run.


async def _run(files: list[DiffFile]) -> RunReport:
    return await run_review(
        **_LINE,
        files=files,
        hunks=[_hunk(f.path) for f in files],
        rules=_rules(*[f.path for f in files]),
        reviewer=_REVIEWER,
        overlay=_OVERLAY,
        stored={},
        judge=_Judge(),
        allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY, whole_change=False,
    )


@pytest.mark.asyncio
async def test_the_run_counts_the_files_no_entity_rule_could_reach() -> None:
    """Three files, two of them absent from the base, all three rule-covered.

    `_rules` binds a rule to every path, so all three land in `with_rules` — and
    that is the discriminating shape: a run that reported only the buckets would
    say "3 of 3 had rules" about a change where two files could never have
    received an entity one.
    """
    report = await _run([
        DiffFile(operation="added", path="new.py"),
        DiffFile(operation="modified", path="moved.py", previous_path="was.py"),
        DiffFile(operation="modified", path="old.py"),
    ])

    reach = report.coverage.rule_reach
    assert reach is not None
    assert reach.with_rules == 3, "the fixture stopped binding rules to every path"
    assert reach.entity_rules_could_not_bind == 2
    assert reach.total == report.coverage.selected, (
        "the orthogonal count joined the sum — a reader can no longer check the "
        "three against `selected`"
    )


@pytest.mark.asyncio
async def test_a_change_that_created_no_file_reports_zero_rather_than_absence() -> None:
    """The control at the run level, and it is the arm a broken wiring passes.

    A run that never consulted the predicate reports `0` here too. What separates
    it from this one is the arm above — so these two are only evidence together,
    and neither is worth reading alone.
    """
    report = await _run([DiffFile(operation="modified", path="old.py")])

    reach = report.coverage.rule_reach
    assert reach is not None
    assert reach.entity_rules_could_not_bind == 0
    assert reach.total == report.coverage.selected
