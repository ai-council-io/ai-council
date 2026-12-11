"""Staleness had two axes and both were about WHERE the commits stand.

`_staleness_reason` compared the branch tip against `overlay_sha` and the base
tip against `overlay_base_sha`. Neither says anything about HOW the overlay was
built, so a change to the building code moves no sha, marks no overlay stale, and
never reaches the data. Two instances in one week, and the second is the one that
blocks a tracker item:

    merge_layer_results replacing a node   fixed 2026-09-01; its own entry closes
    instead of merging properties          with "overlays are rewritten only
                                           by recomputation" — the fix cannot land
    the D2 rooting shift                   was BLOCKED on exactly this: fixing
                                           the write side leaves every existing
                                           node on the old coordinates, MIXED into
                                           one layer with the new ones rather than
                                           shifted uniformly, and nothing would
                                           recompute them. Shipped 2026-09-02;
                                           the bump to recipe "2" IS the
                                           invalidation, which is the whole point

So the blocker is not on the read side or the write side. It is the staleness
rule, which belongs to neither — which is why moving the fix between them left it
in place. `packages/shared/.../overlay_recipe.py` carries the constant and the
rule for bumping it; this file pins the axis that reads it.

The direction is deliberate and one-way: an unrecognised recipe reads as STALE.
An overlay written before the stamp existed carries none, and that absence is
answered "recompute" — the 291 288 nodes are that population, and assuming they
match is the claim this exists to stop anyone making.
"""

from __future__ import annotations

import pytest
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE
from graph_service.domain import branches

_TIP = "aaaaaaa"
_BASE = "bbbbbbb"


def _reason(
    *,
    recipe_computed_under: str,
    current_recipe: str = OVERLAY_RECIPE,
    computed_from: str = _TIP,
    tip: str = _TIP,
    base_computed_from: str = _BASE,
    live_base_tip: str = _BASE,
) -> str:
    """Everything standing still unless a test says otherwise.

    The defaults are the FRESH case on both commit axes, so any reason that comes
    back is attributable to the recipe rather than to a commit that moved — the
    input on which a version without the third axis must answer differently.
    """
    return branches._staleness_reason(
        computed_from=computed_from,
        tip=tip,
        base_computed_from=base_computed_from,
        base_branch="main",
        live_base_branch="main",
        live_base_tip=live_base_tip,
        recipe_computed_under=recipe_computed_under,
        current_recipe=current_recipe,
    )


def test_an_overlay_built_under_the_current_recipe_is_fresh() -> None:
    """The control, and it must come first.

    An axis that reported staleness for everything would satisfy every assertion
    below while ordering a permanent full recompute of the whole install. This is
    the row that tells the two apart.
    """
    assert _reason(recipe_computed_under=OVERLAY_RECIPE) == ""


def test_a_changed_recipe_is_stale_even_though_neither_commit_moved() -> None:
    """The discriminating input, and the reason this axis exists.

    Both commits stand still, so the shipped two-axis rule answers "fresh" — and
    the overlay describes a difference computed by code that no longer exists.
    """
    assert _reason(recipe_computed_under="0") == branches.OVERLAY_RECIPE_CHANGED


def test_an_overlay_the_writer_before_kr17_built_is_stale() -> None:
    """Recipe "2" overlays left the stub mark on real nodes (KR-17): only a full pass rewrites them, and
    only a changed recipe asks for one."""
    assert _reason(recipe_computed_under="2") == branches.OVERLAY_RECIPE_CHANGED


def test_an_overlay_with_no_recorded_recipe_is_stale() -> None:
    """Every overlay in the graph today, and the forced invalidation D2 needs.

    Absence is answered "recompute" rather than "assume it matches". The opposite
    reading is not conservative — it silently vouches for coordinates nobody can
    check, which is the claim the whole axis exists to stop.
    """
    assert _reason(recipe_computed_under="") == branches.OVERLAY_RECIPE_CHANGED


def test_a_changed_recipe_outranks_a_moved_branch() -> None:
    """Which reason wins decides how much work is done, not just what is printed.

    `branch_moved` permits an INCREMENTAL rescan — only the paths that changed
    between the two commits. Under a changed recipe that would rewrite the
    changed files under the new recipe and leave every unchanged file on the old
    one: a single overlay holding two coordinate systems, which is the outcome
    the tracker calls strictly worse than the uniform shift it replaces.
    """
    assert _reason(
        recipe_computed_under="0", computed_from="older", tip=_TIP,
    ) == branches.OVERLAY_RECIPE_CHANGED


def test_a_never_computed_overlay_still_says_so() -> None:
    """`never_computed` keeps precedence: an overlay that does not exist is not
    an overlay built under an old recipe, and telling the reader otherwise would
    describe work that never happened."""
    assert _reason(
        recipe_computed_under="", computed_from="",
    ) == branches.OVERLAY_NEVER_COMPUTED


def test_the_commit_axes_still_work_under_a_matching_recipe() -> None:
    """The second control: adding an axis must not swallow the two that shipped.

    A rule that returned `recipe_changed` for everything, or that stopped reading
    the commits once the recipe matched, would pass every test above.
    """
    assert _reason(
        recipe_computed_under=OVERLAY_RECIPE, computed_from="older",
    ) == branches.OVERLAY_BRANCH_MOVED
    assert _reason(
        recipe_computed_under=OVERLAY_RECIPE, base_computed_from="older",
    ) == branches.OVERLAY_BASE_MOVED


# --- the recipe has one owner ------------------------------------------------


def test_the_reader_takes_the_recipe_from_the_shared_constant() -> None:
    """One idea, one place — the lesson this session already paid for once today.

    graph-service must not carry a literal of its own: a second copy would be
    right until the day somebody bumps one of them, and the failure would be an
    overlay that silently never recomputes. Asserting `is` rather than `==` so
    two equal-but-separate literals fail.
    """
    assert branches.OVERLAY_RECIPE is OVERLAY_RECIPE


def test_the_current_recipe_is_a_declared_value_not_an_empty_default() -> None:
    """The floor. An empty constant makes every comparison above compare two
    empty strings, and every test in this file would pass over a vacuum."""
    assert OVERLAY_RECIPE, "the recipe is empty — every comparison here is vacuous"


# --- what the reader is told -------------------------------------------------


@pytest.mark.parametrize("reason", [branches.OVERLAY_RECIPE_CHANGED])
def test_every_reason_has_a_sentence_for_a_person(reason: str) -> None:
    """A new reason with no rendering is a value computed and dropped one hop
    from the reader — the shape this base has fixed repeatedly. The sentence must
    not read as "we never looked", which is what `never_computed` means and is
    false here: we looked, under rules that have since changed."""
    from graph_service.domain import edge_versioning

    sentence = edge_versioning._OVERLAY_LAG.get(reason, "")
    assert sentence, f"{reason} reaches a reader with no sentence"
    assert "never" not in sentence.lower(), (
        "the sentence reads as 'never computed', which is a different fact"
    )


def test_the_reason_the_orchestrator_reads_is_the_word_graph_service_writes() -> None:
    """The planner gives `recipe_changed` its full pass by the word on the wire (KR-17); the two
    services do not import each other, so the word lives in shared and this pins that both say it."""
    from ai_council_shared.overlay_recipe import RECIPE_CHANGED

    assert branches.OVERLAY_RECIPE_CHANGED == RECIPE_CHANGED
