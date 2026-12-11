"""The size budget that makes convention delivery possible at all.

Measured 2026-07-27 on this project: `list_conventions(severity="must")` rendered
~71 KB and `check_conventions_before_editing` ~77 KB. Both overflowed the client's
tool-result cap, and the overflow artifact is ONE line of JSON — so the documented
fallback ("read the saved file in chunks") has no line boundaries to chunk on. The
workspace mentor and the worker both hit this in the same session.

The red line: the `never-truncate-convention-text-when-delivering-it` MUST. A body
is delivered whole or omitted by name — never clipped.
"""
from __future__ import annotations

from mcp_server.tools.response_budget import (
    by_severity,
    severity_rank,
    share_budget,
    take_within_budget,
    take_within_share,
)


def _conv(name: str, size: int, severity: str = "must") -> dict:
    return {"name": name, "severity": severity, "description": "x" * size}


def _size(c: dict) -> int:
    return len(c["description"]) + len(c["name"])


class TestTakeWithinBudget:
    def test_everything_fits(self) -> None:
        items = [_conv("a", 10), _conv("b", 10)]
        taken, omitted = take_within_budget(items, _size, budget=100)
        assert taken == items
        assert omitted == 0

    def test_stops_on_a_whole_item_boundary(self) -> None:
        items = [_conv("a", 40), _conv("b", 40), _conv("c", 40)]
        taken, omitted = take_within_budget(items, _size, budget=90)
        # 41 + 41 = 82 fits; a third would be 123 > 90.
        assert [c["name"] for c in taken] == ["a", "b"]
        assert omitted == 1

    def test_never_clips_a_body(self) -> None:
        """The contract: what comes back is byte-identical to what went in."""
        items = [_conv("a", 500), _conv("b", 500)]
        taken, _ = take_within_budget(items, _size, budget=600)
        assert taken[0]["description"] == items[0]["description"]

    def test_a_single_oversized_item_is_still_delivered_whole(self) -> None:
        """Dropping it would hide the rule; clipping it is forbidden. Overshooting
        by one item is the lesser evil."""
        items = [_conv("huge", 5_000)]
        taken, omitted = take_within_budget(items, _size, budget=100)
        assert len(taken) == 1
        assert len(taken[0]["description"]) == 5_000
        assert omitted == 0

    def test_an_oversized_first_item_does_not_drag_the_rest_in(self) -> None:
        items = [_conv("huge", 5_000), _conv("small", 10)]
        taken, omitted = take_within_budget(items, _size, budget=100)
        assert [c["name"] for c in taken] == ["huge"]
        assert omitted == 1

    def test_empty(self) -> None:
        assert take_within_budget([], _size, budget=100) == ([], 0)

    def test_negative_sizes_do_not_break_accounting(self) -> None:
        taken, omitted = take_within_budget(
            [_conv("a", 10)], lambda _c: -50, budget=10,
        )
        assert len(taken) == 1
        assert omitted == 0


class TestSeverityOrdering:
    def test_rank_order(self) -> None:
        assert severity_rank("must") < severity_rank("should") < severity_rank("note")

    def test_unknown_severity_sorts_last(self) -> None:
        assert severity_rank("wat") > severity_rank("note")
        assert severity_rank("") > severity_rank("note")

    def test_case_insensitive(self) -> None:
        assert severity_rank("MUST") == severity_rank("must")

    def test_must_wins_the_budget_over_a_note(self) -> None:
        """The whole point of ordering: a budget cut must never shed a MUST while
        keeping a note."""
        items = [
            _conv("note-rule", 80, severity="note"),
            _conv("should-rule", 80, severity="should"),
            _conv("must-rule", 80, severity="must"),
        ]
        taken, omitted = take_within_budget(
            by_severity(items, lambda c: c["severity"]), _size, budget=100,
        )
        assert [c["name"] for c in taken] == ["must-rule"]
        assert omitted == 2

    def test_ordering_is_stable_within_a_tier(self) -> None:
        items = [_conv(n, 1) for n in ("a", "b", "c")]
        assert [c["name"] for c in by_severity(items, lambda c: c["severity"])] == [
            "a", "b", "c",
        ]


class TestShareBudget:
    """Splitting one page between several sections that all want it (AF-14).

    The defect this was written for: `curate_knowledge` charged its budget to ONE of
    six axes and gave the other five row caps chosen an axis at a time. Measured on
    this project's base, the four signal axes at their own caps come to 26 071
    characters between them — over the whole 24 000 page — while each cap looked
    reasonable in isolation. Row caps do not compose; a share does.
    """

    def test_everything_fits_and_nothing_is_taken_away(self) -> None:
        assert share_budget([100, 200, 50], 1_000) == [100, 200, 50]

    def test_a_small_section_gives_its_surplus_to_a_large_one(self) -> None:
        """The ordinary curation report: one enormous axis, the rest a few rows each.

        This is what keeps the change invisible on a normal page — the clusters still
        get almost everything.
        """
        given = share_budget([10_000, 300, 200], 5_000)
        assert given[1:] == [300, 200], "the small sections were cut before the big one"
        assert given[0] == 4_500, "the surplus did not roll to the section that needed it"

    def test_sections_that_are_all_oversized_split_evenly(self) -> None:
        """The case a per-section constant gets wrong: none may take the page."""
        given = share_budget([10_000, 10_000, 10_000], 900)
        assert given == [300, 300, 300]

    def test_no_section_can_take_the_page_from_another(self) -> None:
        """The property, stated as a property: whatever the asks, everyone gets some."""
        given = share_budget([1_000_000, 500, 400, 300], 2_000)
        assert all(g > 0 for g in given), given
        assert sum(given) <= 2_000

    def test_the_total_never_exceeds_the_budget(self) -> None:
        for costs, budget in (
            ([7, 7, 7], 20), ([1, 1, 1000], 10), ([0, 0, 0], 100), ([5], 3),
        ):
            assert sum(share_budget(costs, budget)) <= budget, (costs, budget)

    def test_an_empty_section_is_offered_nothing(self) -> None:
        """A zero-cost axis must not hold a share the axes with rows could use."""
        assert share_budget([0, 100, 0], 1_000) == [0, 100, 0]
        assert share_budget([0, 10_000, 0], 500) == [0, 500, 0]

    def test_a_budget_of_zero_gives_nothing_rather_than_looping(self) -> None:
        assert share_budget([100, 100], 0) == [0, 0]
        assert share_budget([100, 100], -5) == [0, 0]

    def test_a_share_too_small_to_split_stops_rather_than_spinning(self) -> None:
        """Termination is a property here, not a detail: the loop keeps handing out
        the remainder, and a remainder smaller than the number of hungry sections has
        to end it."""
        assert sum(share_budget([50] * 10, 3)) <= 3


class TestTakeWithinShare:
    """Whole rendered rows inside ONE section's share of a divided page.

    The contrast with `take_within_budget` is the point. There the first item is always
    taken, because a convention must never be hidden by its own size. A section's share is
    a promise made to the OTHER sections of the same page: an oversized first row forced
    through spends their allowance, and the page overshoots by exactly the amount the
    division existed to prevent.
    """

    def test_everything_fits(self) -> None:
        assert take_within_share(["ab", "cd"], 100) == (["ab", "cd"], 0)

    def test_stops_on_a_whole_row_boundary(self) -> None:
        # Each row costs its length plus the newline that joins it: 4 + 4 fits in 9, 12 does not.
        assert take_within_share(["abc", "def", "ghi"], 9) == (["abc", "def"], 1)

    def test_an_oversized_first_row_is_not_forced_in(self) -> None:
        assert take_within_share(["x" * 500, "y"], 100) == ([], 2)

    def test_a_share_of_zero_keeps_nothing_and_counts_everything(self) -> None:
        assert take_within_share(["a", "b", "c"], 0) == ([], 3)
        assert take_within_share(["a", "b", "c"], -7) == ([], 3)

    def test_nothing_to_take(self) -> None:
        assert take_within_share([], 100) == ([], 0)
        assert take_within_share([], 0) == ([], 0)

    def test_what_is_kept_is_byte_identical(self) -> None:
        rows = ["  <row a=\"1\">text</row>", "  <row a=\"2\">more</row>"]
        kept, _ = take_within_share(rows, 1_000)
        assert kept == rows
