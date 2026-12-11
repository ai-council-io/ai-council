"""Graph merging folds groups and never re-partitions them.

The directory anchor was chosen for a property, not a taste: the graph MERGES
directories and never splits them, so grouping stays a refinement lattice —
adding a file can coarsen a grouping but cannot re-partition it, and the bridge
case (one file joining two previously separate clusters) dies by construction.

**That property is a constraint on the MAPPING, not on the merge.** The graph's
own answer is per FILE (`File -> CodeModule -> CodePackage`); a per-file mapping
would put two files of one directory in two components and split the directory.
So the load-bearing test here is not "merging works" — it is that the reduction
from per-file to per-directory REFUSES a directory whose files disagree, and that
every pre-merge group survives whole inside a post-merge one.

Measured on this deployment: files map to exactly one package, none to two. That
is a property of the DATA — the schema permits two and the design document says
so — which is why the refusal is tested on a shape the live graph does not
currently contain.
"""

from __future__ import annotations

import pytest
from review_service.domain.grouping import (
    Grouping,
    component_of_directory,
    group_units,
    merge_by_component,
)
from review_service.domain.unit_identity import DiffFile, select_units


def _grouping(*paths: str) -> Grouping:
    return group_units(select_units(
        [DiffFile(operation="modified", path=p) for p in paths]))


def _members(grouping: Grouping) -> list[set[str]]:
    return [{unit.path for unit in group} for group in grouping.groups]


# --- the lattice property, and the input that could break it ----------------


def test_every_group_survives_whole_inside_a_merged_one() -> None:
    """Coarsening, stated as the property a reader checks.

    Not "the count went down" — a merge that re-partitioned would also reduce the
    count, and would look correct on any fixture whose directories happen to be
    singletons. This asserts containment: each pre-merge group is a SUBSET of
    some post-merge group.
    """
    before = _grouping("api/a.py", "api/b.py", "web/c.py", "core/d.py")
    after = merge_by_component(
        before, {"api": "svc", "web": "svc"}, enabled=True)

    for group in _members(before):
        assert any(group <= bigger for bigger in _members(after)), (
            f"{group} was split across merged groups — the grouping was "
            f"re-partitioned, not coarsened"
        )


def test_directories_of_one_component_become_one_group() -> None:
    """The merge actually merges — the control for the containment test above,
    which an implementation returning its input unchanged would also satisfy."""
    merged = merge_by_component(
        _grouping("api/a.py", "web/c.py", "core/d.py"),
        {"api": "svc", "web": "svc"},
        enabled=True,
    )

    assert {"api/a.py", "web/c.py"} in _members(merged)
    assert {"core/d.py"} in _members(merged)


def test_a_directory_the_graph_does_not_know_keeps_its_own_group() -> None:
    """The ordinary case on a project whose package layer covers little.

    Package-layer coverage runs 0% to 96.8% across this deployment's projects, so
    an unmapped directory is not a degradation — it is most of two projects.
    """
    merged = merge_by_component(
        _grouping("docs/a.md", "docs/b.md", "sql/c.sql"), {}, enabled=True)

    assert _members(merged) == [{"docs/a.md", "docs/b.md"}, {"sql/c.sql"}]


# --- the reduction refuses rather than choosing ------------------------------


def test_a_directory_whose_files_disagree_is_left_out() -> None:
    """The load-bearing refusal, on a shape the live graph does not contain.

    Assigning such a directory either component would split the other's files
    away from their own directory on the next run — re-partitioning. Picking
    between them is the arbitrary `head(collect(...))` the anchor exists to
    avoid.
    """
    reduced = component_of_directory({
        "api/a.py": "svc-one",
        "api/b.py": "svc-two",
        "web/c.py": "svc-one",
    })

    assert reduced == {"web": "svc-one"}


def test_a_directory_whose_files_agree_is_assigned() -> None:
    """The control. A reduction that dropped everything would satisfy the
    refusal above and disable merging entirely — indistinguishable from a graph
    that knows nothing, and green on every fixture that only plants a conflict."""
    reduced = component_of_directory({"api/a.py": "svc", "api/b.py": "svc"})

    assert reduced == {"api": "svc"}


def test_a_root_level_file_is_not_confused_with_an_unknown_directory() -> None:
    """`posixpath.dirname("main.py")` is `""`, a legitimate directory key.

    A reduction that used the empty string to mean "no component" would silently
    refuse to merge every file at the repository root — and would look correct
    everywhere else.
    """
    reduced = component_of_directory({"main.py": "root-pkg", "api/a.py": "svc"})

    assert reduced == {"": "root-pkg", "api": "svc"}


@pytest.mark.parametrize("component", ["", "   "])
def test_a_blank_component_is_not_a_component(component: str) -> None:
    """An empty answer from the graph must not become a group key.

    Otherwise every directory the graph could not resolve merges into ONE huge
    group keyed on the empty string — the opposite of the truth, and the worst
    available outcome: units reviewed beside neighbours they have nothing to do
    with, reported as grouped.
    """
    reduced = component_of_directory({"api/a.py": component, "web/b.py": "svc"})

    assert reduced == {"web": "svc"}


# --- the switch has no default ----------------------------------------------


def test_merging_off_returns_the_grouping_untouched() -> None:
    before = _grouping("api/a.py", "web/c.py")

    assert merge_by_component(
        before, {"api": "svc", "web": "svc"}, enabled=False) == before


def test_a_caller_cannot_reach_the_merge_without_answering() -> None:
    """Structural, because the interesting failure is a FUTURE call site.

    A default would answer for a project that has not measured its own package
    coverage — right for one of this deployment's six projects, dead for two.
    Following `decide_reuse(allow_reuse=...)`, which has no default for the same
    reason.
    """
    import inspect

    parameter = inspect.signature(merge_by_component).parameters["enabled"]

    assert parameter.default is inspect.Parameter.empty
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


# --- the report still adds up ------------------------------------------------


def test_merging_moves_units_out_of_lone_and_never_loses_one() -> None:
    """A unit dropped here is a unit nobody reviews and nobody counts.

    Asserted on the totals rather than on the groups, because the two are
    computed separately and a merge that rebuilt the groups correctly while
    recomputing the counts from the OLD grouping would pass every other test.
    """
    before = _grouping("api/a.py", "web/c.py", "core/d.py")
    after = merge_by_component(before, {"api": "svc", "web": "svc"}, enabled=True)

    assert (before.grouped_units, before.lone_units) == (0, 3)
    assert (after.grouped_units, after.lone_units) == (2, 1)
    assert after.grouped_units + after.lone_units == 3


def test_an_empty_selection_still_reports_no_share() -> None:
    """A share over nothing is not a small number. Kept across the merge, because
    a rebuild that recomputed the counts could easily turn `None` into `0.0` —
    which reads as "nothing was reviewed alone" when the truth is "there was
    nothing to group"."""
    merged = merge_by_component(_grouping(), {}, enabled=True)

    assert merged.lone_share is None
