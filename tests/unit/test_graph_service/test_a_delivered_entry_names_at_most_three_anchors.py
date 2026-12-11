"""A delivered entry explains itself with the anchors that matched, deduplicated, first match first, at most three.

`_matched_by` turns the per-edge anchor lists of a read into the names a reader sees beside the
entry. Nothing held its three properties: an entry bound by a dozen anchors would spend its title
line listing them (the cap, `MAX_DELIVERED_ANCHORS`), several entities of one file match the same
anchor (the dedup), and the first anchor Neo4j matched is the most specific one (the order).

The expected names are derived through `readable_anchor` itself, so this pins what `_matched_by`
does with the names, not how an anchor is spelled for a reader.
"""

from __future__ import annotations

from ai_council_shared.pattern_matching import readable_anchor
from graph_service.domain.knowledge.reads import MAX_DELIVERED_ANCHORS, _matched_by

ANCHORS = [
    "graph_service.domain.knowledge.reads",
    "graph_service.domain.knowledge.entries",
    "graph_service.domain.knowledge.listing",
    "graph_service.domain.knowledge.merge",
]


def _names(raws: list[str]) -> list[str]:
    return [readable_anchor(r) for r in raws]


def test_the_cap_is_three() -> None:
    assert MAX_DELIVERED_ANCHORS == 3


def test_a_dozen_anchors_are_cut_to_the_cap_in_the_order_they_matched() -> None:
    names = _matched_by({"matched_by": [[ANCHORS[0], ANCHORS[1]], [ANCHORS[2], ANCHORS[3]]]})
    assert names == _names(ANCHORS)[:MAX_DELIVERED_ANCHORS]


def test_an_anchor_matched_by_several_entities_is_named_once() -> None:
    names = _matched_by({"matched_by": [[ANCHORS[0]], [ANCHORS[0], ANCHORS[1]], [ANCHORS[1]]]})
    assert names == _names(ANCHORS[:2])


def test_an_edge_without_anchors_gives_no_reason() -> None:
    """Edges linked before anchors were recorded carry nothing, and nothing is invented for them."""
    assert _matched_by({"matched_by": [None, []]}) == []
    assert _matched_by({}) == []
