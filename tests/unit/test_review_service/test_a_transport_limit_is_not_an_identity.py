"""Cutting a big group into call-sized pieces must not move any fingerprint.

A merged component can hold hundreds of files; a model call cannot. So a group is
cut — and the anchor stays the GROUP's, never the piece's.

**The load-bearing test is the one that changes `max_units` and asserts the
fingerprint stands still.** Every other assertion here — no unit lost, pieces the
right size, deterministic order — is satisfied by an implementation that names
each piece (`svc#3`, `svc/chunk-2`), which is the natural thing to write and is
quietly expensive: the anchor is inside the unit fingerprint, so raising the limit
because the model got a bigger window would stale every unit of every large
component. The run would re-review work whose inputs did not move, and the report
would say the rules changed — because nothing else in the fingerprint can explain
it.
"""

from __future__ import annotations

import pytest
from review_service.domain.grouping import (
    MAX_UNITS_PER_CALL,
    Grouping,
    group_units,
    merge_by_component,
    split_for_transport,
)
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    fingerprint,
    select_units,
)

_REVIEWER = ReviewerIdentity(reviewer_class="conventions", prompt_text="Judge it.")
_OVERLAY = OverlayWatermark(tip_sha="tip", base_sha="base")
_RULE = RuleIdentity(fqn="convention/x", content_hash="h1")


def _one_component(count: int) -> Grouping:
    """One merged component holding ``count`` files across two directories."""
    grouping = group_units(select_units([
        DiffFile(operation="modified", path=f"api/f{i:03d}.py")
        for i in range(count // 2)
    ] + [
        DiffFile(operation="modified", path=f"web/f{i:03d}.py")
        for i in range(count - count // 2)
    ]))
    return merge_by_component(
        grouping, {"api": "svc", "web": "svc"}, enabled=True)


def _sign(anchor: str, path: str) -> str:
    from review_service.domain.unit_identity import unit_key

    result = fingerprint(
        key=unit_key("modified", path),
        material="@@ -1 +1 @@\n-a\n+b\n",
        rules=(_RULE,),
        reviewer=_REVIEWER,
        group_anchor=anchor,
        overlay=_OVERLAY,
    )
    assert not result.unusable_reason, result.unusable_reason
    return result.value


# --- the load-bearing property ----------------------------------------------


def test_the_fingerprint_does_not_move_when_the_call_size_does() -> None:
    """The discriminating input, and the reason this module exists.

    Two splits of one grouping at different limits. An anchor naming the piece
    gives a different value here and passes every other test in this file — and
    the cost lands on the day somebody tunes the limit, as a full re-review
    reported as "the inputs changed".
    """
    grouping = _one_component(12)

    def signed(max_units: int) -> dict[str, str]:
        # EVERY unit, signed with the anchor of the piece it landed in — not just
        # the unit that happens to start a piece. Measured: comparing only piece
        # LEADERS made this test blind to `anchor = f"{anchor}#{index}"`, because
        # the first unit of the group leads piece 0 at every limit and `#0`
        # matches `#0`. The assertion was right and the input did not
        # discriminate, which is this file's own subject one level up.
        return {
            unit.path: _sign(piece.anchor, unit.path)
            for piece in split_for_transport(grouping, max_units=max_units)
            for unit in piece.units
        }

    small, large = signed(2), signed(100)

    assert set(small) == set(large), "the two splits cover different units"
    assert len(small) == 12, "the fixture lost units — nothing was compared"
    for path in small:
        assert small[path] == large[path], (
            f"{path} signs differently at two call sizes: the anchor carries a "
            f"transport number, so raising the limit stales the whole component"
        )


def test_every_piece_of_one_group_carries_that_group_s_anchor() -> None:
    """Stated directly as well. Kept after the fingerprint test was widened to
    every unit: this one names the property, and the sharper test proves the
    COST."""
    pieces = split_for_transport(_one_component(12), max_units=5)

    assert len(pieces) > 1, "nothing was split — the fixture is too small"
    assert {p.anchor for p in pieces} == {"svc"}


# --- nothing is lost, duplicated, or reordered -------------------------------


def test_the_pieces_hold_exactly_the_units_the_groups_held() -> None:
    """A unit dropped here is a unit nobody reviews and nobody counts; a unit
    duplicated is one reviewed twice and counted twice. Both are invisible from
    a per-piece assertion, so this compares the whole multiset."""
    grouping = _one_component(11)
    before = [unit for group in grouping.groups for unit in group.units]

    after = [unit for piece in split_for_transport(grouping, max_units=3)
             for unit in piece.units]

    assert sorted(before, key=lambda k: k.path) == sorted(after, key=lambda k: k.path)
    assert len(after) == 11


def test_the_same_grouping_cuts_the_same_way_twice() -> None:
    """A piece is what the model sees as "the neighbours". Two runs disagreeing
    about that produce two different reviews of one unchanged unit."""
    grouping = _one_component(9)

    first = split_for_transport(grouping, max_units=4)
    second = split_for_transport(grouping, max_units=4)

    assert first == second


def test_no_piece_exceeds_the_limit() -> None:
    pieces = split_for_transport(_one_component(11), max_units=4)

    assert [len(p) for p in pieces] == [4, 4, 3]


def test_a_group_within_the_limit_is_left_as_one_piece() -> None:
    """The control for the size assertion: an implementation that cut every group
    into single units would satisfy "no piece exceeds the limit" and destroy the
    grouping entirely — which is the whole value the module exists for."""
    pieces = split_for_transport(_one_component(4), max_units=20)

    assert len(pieces) == 1
    assert len(pieces[0]) == 4


def test_an_empty_grouping_yields_no_pieces() -> None:
    assert split_for_transport(group_units([]), max_units=5) == ()


# --- the limit refuses what it cannot make safe ------------------------------


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_below_one_is_refused(limit: int) -> None:
    """Zero cuts every group into no pieces at all — a run that reviews nothing
    and says nothing about it. Refused rather than clamped, because a clamp looks
    identical on every valid input."""
    with pytest.raises(ValueError, match="at least one unit"):
        split_for_transport(_one_component(4), max_units=limit)


def test_the_default_limit_is_a_transport_number_and_says_so() -> None:
    """Pinned loosely on purpose. The value is a transport bound and may be tuned
    whenever the model's window changes — which is exactly what the property at
    the top of this file makes free. A test asserting an exact number would make
    that tuning look like a behaviour change."""
    assert MAX_UNITS_PER_CALL >= 2
    assert len(split_for_transport(_one_component(4))) == 1


# --- the anchor is carried, and only a merged grouping can show it -----------


def test_a_second_merge_keeps_the_first_one_s_anchor() -> None:
    """Why `UnitGroup` carries the anchor instead of anyone re-deriving it.

    Straight out of `group_units` the anchor IS `dirname(path)`, so a
    re-derivation agrees and no test can tell the two apart — measured: the
    mutation that re-derived it from the first member's path survived every
    assertion in this file and its sibling. Only a grouping that has ALREADY been
    merged separates them: there the anchor is a component, and `dirname` gives
    the directory back, silently undoing the merge.
    """
    once = merge_by_component(
        _plain("api/a.py", "web/b.py"), {"api": "svc", "web": "svc"}, enabled=True)
    twice = merge_by_component(once, {}, enabled=True)

    assert [g.anchor for g in once.groups] == ["svc"]
    assert [g.anchor for g in twice.groups] == ["svc"], (
        "the second merge re-derived the anchor from a member's path and undid "
        "the first — two answers to 'what is this group about'"
    )
    assert len(twice.groups) == 1


def _plain(*paths: str) -> Grouping:
    return group_units(select_units(
        [DiffFile(operation="modified", path=p) for p in paths]))
