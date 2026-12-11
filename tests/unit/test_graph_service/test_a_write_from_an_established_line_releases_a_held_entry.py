"""Which write establishes a held entry's line, and the title search that lets it find the entry (HK-7.43 4d).

The real graph behaviour is pinned on Neo4j (`test_a_held_entry_is_released_by_a_write_from_an_established_line_neo4j`);
this file pins the decision and the two places a later edit can quietly drop it.
"""

from __future__ import annotations

from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.held import (
    HELD_AT,
    HELD_LINES,
    HELD_REASON,
    LINE_UNMEASURED,
    RELEASE_BY_LINE_CYPHER,
    EntryLayer,
    line_established,
)
from graph_service.domain.knowledge.rows import _title_candidates_cypher

_ANCHORS = [BranchAnchor(repo_id="r", branch="feat", commit_sha="")]


def test_a_write_with_anchors_and_no_mark_establishes_its_line() -> None:
    assert line_established(EntryLayer(), _ANCHORS)


def test_a_write_marked_unmeasured_establishes_nothing() -> None:
    assert not line_established(EntryLayer(line_unmeasured="no hook reported a branch"), _ANCHORS)


def test_a_write_without_anchors_establishes_nothing() -> None:
    assert not line_established(EntryLayer(), None)
    assert not line_established(EntryLayer(), [])


def test_a_held_or_provisional_write_establishes_nothing() -> None:
    assert not line_established(EntryLayer(held_reason="unknown line"), _ANCHORS)
    assert not line_established(EntryLayer(provisional=True), _ANCHORS)


def test_the_release_lifts_the_hold_and_the_mark_together() -> None:
    for prop in (HELD_REASON, HELD_AT, HELD_LINES, LINE_UNMEASURED):
        assert f"k.{prop}" in RELEASE_BY_LINE_CYPHER, prop


def test_a_held_candidate_counts_as_seen_and_the_line_s_own_comes_first() -> None:
    query = _title_candidates_cypher("LINE_PREDICATE")
    assert f"k.{HELD_REASON} IS NOT NULL" in query, "a held entry's parking place is no claim about a line"
    order = query[query.index("ORDER BY"):]
    assert order.startswith("ORDER BY line_seen DESC, seen DESC"), "the writer's own namesake wins over a held one"
