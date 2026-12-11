"""Per-group cap with backfill for search results (AM-4.3).

One file with forty matching entities eats a whole page, and the caller never learns
that eleven other files also matched. `grep_code` already caps matches per file and
reports the suppressed count as `total="N"` — entity search has no such cap at all.

## The backfill is the part that makes a cap worth having

Capping alone shrinks the page: cap 3 across 4 groups returns 12 where the caller asked
for 20, so the cap costs recall to buy spread. Backfill takes the remainder from groups
that still have candidates, so the page stays full AND spreads across more files. Without
it, "diversification" is just truncation with extra steps.

## Order is never reshuffled

AM-4.2 gave the lexical search a relevance rank, so results arrive most-relevant-first.
Diversification selects a SUBSET; it must not reorder what survives, or the exact hit
that the rank was built to protect could be displaced by the diversifier instead.
"""

from __future__ import annotations

from typing import Any

from mcp_server.tools.diversify import diversify, group_key_for_entity


def _items(*spec: tuple[str, int]) -> list[dict[str, Any]]:
    """Build items as (group, count) pairs — `[("a", 3)]` → three items in group a."""
    out: list[dict[str, Any]] = []
    for group, count in spec:
        for i in range(count):
            out.append({"g": group, "id": f"{group}{i}"})
    return out


def _ids(items: list[dict[str, Any]]) -> list[str]:
    return [i["id"] for i in items]


def _diversify(items: list[dict[str, Any]], cap: int, limit: int):
    return diversify(items, group_of=lambda i: i["g"], cap=cap, limit=limit)


class TestTheCap:
    def test_one_dominant_group_does_not_get_the_whole_page(self) -> None:
        """With ten from `a` and two from `b`, `b` must appear in the first three rows.

        Not "`a` is cut to three and the page ends there" — that is the cap without the
        backfill, and it would hide seven entities the caller had room for. The cap
        decides ORDER OF ADMISSION; the limit decides how many rows there are.
        """
        kept, suppressed = _diversify(_items(("a", 10), ("b", 2)), cap=3, limit=20)
        assert _ids(kept)[:5] == ["a0", "a1", "a2", "b0", "b1"]
        assert len(kept) == 12, "rows the caller had room for were dropped"
        assert suppressed == 0

    def test_the_cap_bites_when_slots_are_contested(self) -> None:
        """Only a full page can force something out."""
        kept, suppressed = _diversify(_items(("a", 10), ("b", 2)), cap=3, limit=6)
        assert _ids(kept)[:5] == ["a0", "a1", "a2", "b0", "b1"]
        assert len(kept) == 6
        assert suppressed == 6

    def test_a_group_smaller_than_the_cap_is_untouched(self) -> None:
        kept, suppressed = _diversify(_items(("a", 2), ("b", 1)), cap=3, limit=20)
        assert len(kept) == 3
        assert suppressed == 0

    def test_a_cap_of_zero_means_no_cap(self) -> None:
        """Matches `grep_code`'s `max_matches_per_file=0` convention."""
        kept, suppressed = _diversify(_items(("a", 10)), cap=0, limit=20)
        assert len(kept) == 10
        assert suppressed == 0


class TestTheBackfill:
    def test_the_page_is_refilled_from_the_capped_group(self) -> None:
        """Cap 2 over one group of 10 would return 2 for a limit of 6."""
        kept, suppressed = _diversify(_items(("a", 10)), cap=2, limit=6)
        assert len(kept) == 6, "the cap shrank the page instead of spreading it"
        assert suppressed == 4

    def test_spread_comes_first_and_the_remainder_fills_after(self) -> None:
        """Every group gets its share BEFORE any group gets a second helping."""
        kept, _ = _diversify(_items(("a", 10), ("b", 1), ("c", 1)), cap=2, limit=6)
        assert _ids(kept)[:4] == ["a0", "a1", "b0", "c0"]
        assert len(kept) == 6
        assert set(_ids(kept)[4:]) <= {"a2", "a3"}

    def test_backfill_never_exceeds_the_limit(self) -> None:
        kept, _ = _diversify(_items(("a", 50), ("b", 50)), cap=2, limit=10)
        assert len(kept) == 10

    def test_nothing_is_suppressed_when_everything_fits(self) -> None:
        kept, suppressed = _diversify(_items(("a", 3), ("b", 3)), cap=2, limit=10)
        assert len(kept) == 6
        assert suppressed == 0, (
            "items that made it into the page through backfill were also counted as "
            "suppressed"
        )


class TestOrderIsPreserved:
    """What "order is preserved" can and cannot mean once backfill exists.

    Strict global order is impossible on purpose: spread-first means `b0` is admitted
    before `a2`, which is the entire point. The guarantees that DO hold, and that the
    AM-4.2 relevance rank needs, are that the top row survives and that no group's
    internal order is shuffled.
    """

    def test_the_top_result_is_never_dropped(self) -> None:
        kept, _ = _diversify(_items(("a", 40)), cap=1, limit=5)
        assert _ids(kept)[0] == "a0"

    def test_within_a_group_relative_order_survives(self) -> None:
        items = _items(("a", 3), ("b", 3))
        kept, _ = _diversify(items, cap=2, limit=6)
        for group in ("a", "b"):
            got = [i for i in _ids(kept) if i.startswith(group)]
            assert got == sorted(got), f"group {group} was reshuffled: {got}"

    def test_backfilled_rows_come_after_the_spread(self) -> None:
        """A backfilled row is a second helping; it must not jump the queue."""
        kept, _ = _diversify(_items(("a", 5), ("b", 1)), cap=1, limit=4)
        assert _ids(kept) == ["a0", "b0", "a1", "a2"]


class TestUngroupedItems:
    """An entity with no file — a Directory, a Technology — is not a concentration.

    Lumping them under one empty key would cap unrelated results against each other,
    so an empty group key means "never capped".
    """

    def test_ungrouped_items_are_not_capped_against_each_other(self) -> None:
        items = _items(("", 10))
        kept, suppressed = _diversify(items, cap=2, limit=20)
        assert len(kept) == 10
        assert suppressed == 0

    def test_ungrouped_items_still_respect_the_limit(self) -> None:
        kept, _ = _diversify(_items(("", 10)), cap=2, limit=4)
        assert len(kept) == 4


class TestEdges:
    def test_an_empty_input_yields_an_empty_page(self) -> None:
        assert _diversify([], cap=3, limit=10) == ([], 0)

    def test_a_limit_of_zero_yields_nothing_and_suppresses_nothing(self) -> None:
        """A caller asking for no rows is not a caller whose rows were suppressed."""
        kept, suppressed = _diversify(_items(("a", 5)), cap=2, limit=0)
        assert kept == []
        assert suppressed == 0


class TestGroupKeyForEntity:
    """What counts as "the same place" for a code entity."""

    def test_the_file_path_is_the_group(self) -> None:
        assert group_key_for_entity({"file_path": "svc/a/b.py", "fqn": "x"}) == "svc/a/b.py"

    def test_without_a_file_the_fqn_container_is_the_group(self) -> None:
        """A method and its class share a container even when neither carries a path."""
        key = group_key_for_entity({"fqn": "python_class/ai-council.pkg.mod.Thing"})
        assert key == "python_class/ai-council.pkg.mod"

    def test_an_entity_with_no_container_is_ungrouped(self) -> None:
        assert group_key_for_entity({"fqn": "technology/runtime/kubernetes"}) != ""
        assert group_key_for_entity({}) == ""
        assert group_key_for_entity({"fqn": ""}) == ""

    def test_a_missing_file_path_does_not_crash_on_none(self) -> None:
        assert group_key_for_entity({"file_path": None, "fqn": "a.b.C"}) == "a.b"
