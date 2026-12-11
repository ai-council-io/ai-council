"""Which units go to the model together, and what the report owes about it.

The unit of ACCOUNTING is a file. The unit of a model CALL is a group, because a
file judged beside its neighbours reads better than one judged alone.

**The anchor is the directory**, and the reason is a property rather than a taste:
the graph only ever MERGES directories and never splits them, so the grouping
stays a refinement lattice — adding a file can coarsen a grouping but cannot
re-partition it, and the bridge case (one file joining two previously separate
clusters) dies by construction. A directory also needs no graph, so yaml, `.sh`,
Dockerfile and `.proto` group like everything else — which matters, because the
package layer covers 0% of files in two of this deployment's six projects.

**A lone file is a legitimate group and it is NOT rare.** Measured 2026-09-01 over
170 real branch overlays, grouping by directory::

    1-5 files    30.0% of changed files land alone
    6-20         45.8%   <- the typical MR
    21-100       24.0%
    100+         19.5%

So on the commonest change nearly half the units are reviewed with no neighbours.
That is the fallback working — and the report carries the number, because a run
whose stated value is "judged beside its neighbours" and which reviewed half its
units alone has done something other than what it says.

## Graph merging COARSENS and never re-partitions — and that is a constraint on
## the mapping, not on the merge

:func:`merge_by_component` folds groups whose directories share a graph component.
The refinement-lattice property above survives only because the mapping it takes
is keyed by DIRECTORY. The graph's own answer is per FILE
(`File -> CodeModule -> CodePackage`), and a per-file mapping would split one
directory across two components — re-partitioning, which is exactly the property
the directory anchor was chosen to guarantee. Reducing per-file to per-directory
is the caller's job, and a directory whose files disagree is REFUSED rather than
assigned: choosing one of two packages is the arbitrary pick this module opens by
rejecting.

Measured on this deployment: files map to exactly one package and none to two —
but that is a property of the DATA. The schema permits two, the design document
says so, and a merge that relies on today's data is a merge that breaks quietly
on tomorrow's.

Merging is enabled per project **by measurement**, never by default: package-layer
coverage runs 0% to 96.8% across the six projects here, a fivefold spread, so
"turn it on everywhere" is a decision that is right for one project and dead for
two. `enabled` therefore has NO DEFAULT — a caller cannot reach the function
without answering, following `decide_reuse(allow_reuse=...)`.

**Merging has no caller yet** — `merge_by_component` is a leaf of step 4a, built
before the model call so that the call inherits a grouping rather than inventing one.
The rest of this module is on the live path: `run_review` groups with `group_units`
and, since 2026-09-23, cuts each group into calls with `split_for_transport` at the
cap its reviewer's posture allows (`units_per_call`). Until then the cutting function
had no caller either, and a directory went to the model as ONE call however many
files it held. The report counts those CALLS (see `Grouping`), so the lone share
above is a floor: cutting can only leave more units without a neighbour.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from ai_council_shared.agent_budgets import REVIEW_UNITS_PER_SIGHTED_CALL

from review_service.domain.unit_identity import ReviewUnit, UnitKey


@dataclass(frozen=True)
class UnitGroup:
    """Units that go to the model together, and the anchor that names them.

    The anchor is CARRIED, not re-derived. It enters the unit fingerprint, and by
    the time a group reaches the model call three separate places could compute
    it — the directory grouping, the component merge, the transport split — which
    is the shape where two answers to one question drift apart with no symptom.
    Here there is one answer and everyone reads it.
    """

    anchor: str
    units: tuple[UnitKey, ...]

    def __len__(self) -> int:
        return len(self.units)

    def __iter__(self) -> Iterator[UnitKey]:
        return iter(self.units)


@dataclass(frozen=True)
class Grouping:
    """Groups of units, plus what the report owes about them.

    A run holds two, and they answer different questions. The DIRECTORY grouping
    (`group_units`, `merge_by_component`) names each unit's group, and its anchor
    signs the unit's fingerprint. The CALLS cut from it (`split_for_transport`) are
    what the model was actually given, and they are what the report carries: its
    counts say which units were judged beside a neighbour. A sighted directory of five
    goes as 2 + 2 + 1, and counting the directory instead would report five judged
    together — the overstatement ``lone_share`` exists to expose.

    The counts are DERIVED from ``groups`` and cannot be passed in: two numbers
    stored beside the groups they describe could disagree with them, and the report
    would carry whichever a caller computed.

    ``lone_share`` is ``None`` over an empty selection rather than ``0.0``: a
    share over nothing is not a small number, and a zero there reads as "nothing
    was reviewed alone" when the truth is "there was nothing to group".
    """

    groups: tuple[UnitGroup, ...]
    grouped_units: int = field(init=False)
    lone_units: int = field(init=False)

    def __post_init__(self) -> None:
        # Frozen, so the derived counts are set the one way a frozen dataclass allows.
        object.__setattr__(
            self, "grouped_units", sum(len(g) for g in self.groups if len(g) > 1),
        )
        object.__setattr__(
            self, "lone_units", sum(len(g) for g in self.groups if len(g) == 1),
        )

    @property
    def lone_share(self) -> float | None:
        """Share of units reviewed with no neighbours."""
        total = self.grouped_units + self.lone_units
        if total == 0:
            return None
        return self.lone_units / total


def group_units(units: Sequence[ReviewUnit]) -> Grouping:
    """Group units by the directory of their path, deterministically.

    Order is fixed — groups by directory name, units by path inside each — and
    that is load-bearing rather than tidy. ``get_problems_by_kind`` picks a
    package with ``head(collect(...))`` after an ORDER BY that ties, so equal rows
    resolve arbitrarily; a review grouped that way would send different
    neighbours to the model on two runs over one diff, and the unit fingerprint's
    group anchor would move with no cause behind it.

    Every unit lands in exactly one group. A unit dropped here is a unit nobody
    reviews and nobody counts — the silent shortfall the reconciliation exists to
    make impossible.
    """
    by_directory: dict[str, list[UnitKey]] = {}
    for unit in units:
        by_directory.setdefault(posixpath.dirname(unit.key.path), []).append(unit.key)

    groups = tuple(
        UnitGroup(anchor=directory, units=tuple(sorted(members, key=lambda k: k.path)))
        for directory, members in sorted(by_directory.items())
    )
    return Grouping(groups=groups)


#: Returned by :func:`component_of_directory` for a directory that cannot be
#: assigned one component. Not an empty string: "" is a legitimate directory key
#: (a file at the repository root), so the two must not share a spelling.
AMBIGUOUS = None


def component_of_directory(
    files_to_components: Mapping[str, str],
) -> dict[str, str]:
    """Reduce the graph's per-FILE answer to the per-DIRECTORY one a merge needs.

    A directory whose files land in more than one component is left out entirely.
    Assigning it either one would split the other's files away from their own
    directory on the next run, which is re-partitioning — the failure the
    directory anchor exists to make impossible — and picking between them is the
    arbitrary `head(collect(...))` this module's docstring opens by rejecting.

    Refusing costs one directory its merge. Choosing costs the lattice, silently,
    on a shape the live data does not currently contain and the schema permits.
    """
    seen: dict[str, set[str]] = {}
    for path, component in files_to_components.items():
        if not component.strip():
            continue
        seen.setdefault(posixpath.dirname(path), set()).add(component)
    return {
        directory: next(iter(components))
        for directory, components in seen.items()
        if len(components) == 1
    }


def merge_by_component(
    grouping: Grouping,
    component_of: Mapping[str, str],
    *,
    enabled: bool,
) -> Grouping:
    """Fold groups whose directories share a component. Coarsens, never splits.

    ``enabled`` is keyword-only with NO DEFAULT. Package-layer coverage across
    this deployment's projects runs 0% to 96.8%, so enabling by default would be
    right for one project and dead for two; a caller that has not measured its own
    project has not earned the answer, and a default would answer for it.

    ``component_of`` is keyed by DIRECTORY (see :func:`component_of_directory`).
    A directory absent from it keeps its own group, which is the ordinary case on
    a project whose package layer covers little — not a degradation.
    """
    if not enabled:
        return grouping

    merged: dict[str, list[UnitKey]] = {}
    for group in grouping.groups:
        # The group's OWN anchor, not one re-derived from a member's path. A
        # second derivation here would be a second answer to "what is this group
        # about", and the two would drift the first time either side changed.
        merged.setdefault(
            component_of.get(group.anchor, group.anchor), []).extend(group.units)

    groups = tuple(
        UnitGroup(anchor=anchor, units=tuple(sorted(members, key=lambda k: k.path)))
        for anchor, members in sorted(merged.items())
    )
    return Grouping(groups=groups)


#: How many units one BLIND model call may carry — a bound on how much diff one prompt
#: holds. The sighted posture has its own, smaller cap (`units_per_call`), because a
#: reviewer standing in a tree explores every unit it is given and its time grows with
#: them.
#:
#: A TRANSPORT bound, and the number is not an identity: see
#: :func:`split_for_transport` for why it may move without staling anything.
MAX_UNITS_PER_CALL = 20


def units_per_call(*, in_tree: bool) -> int:
    """The unit cap for one call of a reviewer in this posture.

    ``in_tree`` is the fact that also picks the reviewer's instruction and signs its
    verdicts (`runner.reviewer_for`) and that the workflow reads to give it a checkout
    (`ReviewMaterialAddress.wants_a_checkout`); the runner passes the same value to all
    of them, so the cap cannot describe a posture the reviewer does not have.

    What it does NOT do: know how fast the reviewer is. The sighted cap is a measured
    number that lives beside the budget it was measured against
    (`agent_budgets.REVIEW_UNITS_PER_SIGHTED_CALL`); this only picks between the two.
    """
    return REVIEW_UNITS_PER_SIGHTED_CALL if in_tree else MAX_UNITS_PER_CALL


def split_for_transport(
    grouping: Grouping, *, max_units: int = MAX_UNITS_PER_CALL,
) -> tuple[UnitGroup, ...]:
    """Cut oversized groups into call-sized pieces WITHOUT touching identity.

    A merged component can hold hundreds of files; a model call cannot. So a group
    is cut — and every piece keeps the group's own anchor.

    **That is the whole property, and the alternative is quietly expensive.** The
    anchor is inside the unit fingerprint. An anchor naming the piece
    (`svc#3`, `svc/chunk-2`) would make the fingerprint depend on a TRANSPORT
    number: raising `max_units` because the model got a bigger window would stale
    every unit of every large component, re-reviewing work whose inputs did not
    move — and the report would say the rules changed, because nothing else in
    the fingerprint can explain it.

    Pieces are cut from the group's already-sorted units, so the same diff cuts
    the same way. Order is not cosmetic here either: a piece is what the model
    sees as "the neighbours", and two runs disagreeing about that would produce
    two different reviews of one unchanged unit.
    """
    if max_units < 1:
        raise ValueError(
            "a call must carry at least one unit — a limit of zero cuts every "
            "group into no pieces, which silently reviews nothing",
        )

    pieces: list[UnitGroup] = []
    for group in grouping.groups:
        for start in range(0, len(group.units), max_units):
            pieces.append(UnitGroup(
                anchor=group.anchor,
                units=group.units[start:start + max_units],
            ))
    return tuple(pieces)
