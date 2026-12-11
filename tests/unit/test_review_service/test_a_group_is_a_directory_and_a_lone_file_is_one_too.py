"""Grouping: which units go to the model together, and what the report owes.

The anchor is the DIRECTORY, and the reason is a property rather than a taste:
the graph only ever MERGES directories and never splits them, so the grouping
stays a refinement lattice — adding a file can coarsen a grouping but cannot
re-partition it, and the bridge case (one file joining two previously separate
clusters) dies by construction. A directory also needs no graph at all, so yaml,
`.sh`, Dockerfile and `.proto` group like everything else.

**A lone file is a legitimate group, not a failure** — and it is not rare.
Measured 2026-09-01 over 170 real branch overlays, grouping by directory::

    1-5 files    30.0% of changed files land alone
    6-20         45.8%   <- the typical MR
    21-100       24.0%
    100+         19.5%

So on the commonest change nearly half the units are reviewed with no neighbours.
That is the fallback working, and the report has to SAY it: a run that silently
reviews half its units alone, while the design's value is stated in terms of
neighbours, is reporting something other than what it did.
"""

from __future__ import annotations

from review_service.domain.grouping import group_units
from review_service.domain.unit_identity import DiffFile, select_units


def _units(*paths: str):
    return select_units([DiffFile(operation="modified", path=p) for p in paths])


def _keys(group) -> list[str]:
    return [k.path for k in group]


# --- the anchor ---------------------------------------------------------------


def test_two_files_in_one_directory_are_one_group() -> None:
    grouping = group_units(_units("api/a.py", "api/b.py"))
    assert len(grouping.groups) == 1
    assert _keys(grouping.groups[0]) == ["api/a.py", "api/b.py"]


def test_files_in_different_directories_are_different_groups() -> None:
    grouping = group_units(_units("api/a.py", "ui/b.tsx"))
    assert [_keys(g) for g in grouping.groups] == [["api/a.py"], ["ui/b.tsx"]]


def test_the_anchor_needs_no_language() -> None:
    """A directory is available for every file, which is the whole reason it beats
    the package layer as the DEFAULT anchor: the package layer covers 0% of files
    in two of this deployment's six projects (they hold only docs)."""
    grouping = group_units(_units("infra/a.yml", "infra/Dockerfile", "infra/b.sh"))
    assert len(grouping.groups) == 1
    assert len(grouping.groups[0]) == 3


def test_a_nested_directory_is_not_merged_into_its_parent() -> None:
    """Merge-only means a coarser grouping is reachable, not that it is taken."""
    grouping = group_units(_units("api/a.py", "api/deep/b.py"))
    assert len(grouping.groups) == 2


def test_files_at_the_repository_root_share_a_group() -> None:
    grouping = group_units(_units("README.md", "Makefile"))
    assert len(grouping.groups) == 1


# --- the lone file ------------------------------------------------------------


def test_a_lone_file_is_a_group_of_one() -> None:
    grouping = group_units(_units("api/only.py"))
    assert [_keys(g) for g in grouping.groups] == [["api/only.py"]]


def test_every_unit_lands_in_exactly_one_group() -> None:
    """The discriminating input for the accounting: grouping feeds the ledger's
    denominator, so a unit dropped here is a unit nobody reviews and nobody
    counts — the silent shortfall this whole step exists to make impossible."""
    units = _units("api/a.py", "api/b.py", "ui/c.tsx", "d.md")
    grouping = group_units(units)
    landed = [k.path for g in grouping.groups for k in g]
    assert sorted(landed) == sorted(u.key.path for u in units)
    assert len(landed) == len(set(landed))


# --- what the report owes -----------------------------------------------------


def test_the_report_counts_the_units_reviewed_alone() -> None:
    grouping = group_units(_units("api/a.py", "api/b.py", "ui/c.tsx", "d.md"))
    assert grouping.grouped_units == 2
    assert grouping.lone_units == 2


def test_a_change_where_nothing_groups_says_so_rather_than_reporting_zero() -> None:
    """The input that separates "measured, and it is all singletons" from "the
    counter never moves". A run over four unrelated files is an ordinary change,
    and reporting 0 lone units for it would be the metric lying in the safe-looking
    direction.
    """
    grouping = group_units(_units("a/x.py", "b/x.py", "c/x.py", "d/x.py"))
    assert grouping.lone_units == 4
    assert grouping.grouped_units == 0
    assert grouping.lone_share == 1.0


def test_a_grouping_over_nothing_reports_no_share() -> None:
    """A share over an empty denominator is not a small number; it is not a
    number. The project's own rule about metrics that cannot be computed."""
    grouping = group_units(())
    assert grouping.groups == ()
    assert grouping.lone_share is None


def test_the_counts_account_for_every_unit() -> None:
    units = _units("api/a.py", "api/b.py", "ui/c.tsx")
    grouping = group_units(units)
    assert grouping.grouped_units + grouping.lone_units == len(units)


# --- determinism --------------------------------------------------------------


def test_the_order_does_not_depend_on_the_order_of_the_diff() -> None:
    """`get_problems_by_kind` picks a package with `head(collect(...))` after an
    ORDER BY that ties, so equal rows resolve arbitrarily. A review that grouped
    that way would send different neighbours to the model on two runs over one
    diff, and the fingerprint's group anchor would move with no cause.
    """
    forward = group_units(_units("ui/b.tsx", "api/a.py", "api/c.py"))
    backward = group_units(_units("api/c.py", "ui/b.tsx", "api/a.py"))
    assert [_keys(g) for g in forward.groups] == [_keys(g) for g in backward.groups]
