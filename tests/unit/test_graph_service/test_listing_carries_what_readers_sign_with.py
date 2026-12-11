"""The paged knowledge listing must project every field its readers depend on (AF-31 follow-up).

Measured 2026-08-19, and it had already shipped: `_build_list_knowledge_cypher` did not ask Neo4j
for `content_hash`. `GET_KNOWLEDGE_CYPHER` did, so the single-entry path saw the real value and the
LISTING path saw nothing — and `_entry_from_row` adds the key only `if "content_hash" in row`, so
the absence was silent rather than an error.

## What it cost

The contradiction-verdict cache (ADR-071) signs a pair with `content_signature(fqn_a, hash_a,
fqn_b, hash_b)` — a hash of BOTH entries' `content_hash`, read off the listing. With the field
absent every pair signed as `sha256("" + "")`, a constant. Verified against the live cache: all 83
stored signatures equalled `content_signature(fqn_a, "", fqn_b, "")`, so no edit to either entry
ever invalidated its verdict. A contradiction that had been resolved kept being reported, and the
whole invalidation mechanism was inert while its unit tests were green.

## Why the unit tests were green, which is the part worth remembering

The curator's tests hand it entry dicts built by hand, and those fixtures carried
`"content_hash": "h-on"` — because the author who wrote the mechanism also wrote the fixture, and
knew what the mechanism needed. So the tests asserted invalidation against data the real read never
produces. That is the same vacuous shape as a mock vouching for its author's assumption, and no
amount of coverage on the curator side could see it: the defect lived in the projection, one
service away.

Hence this test, on the OTHER side of the seam: it asserts what Neo4j is ASKED for, which is the
only thing a fake repository cannot fake. A test that feeds rows in and reads entries out passes on
the broken code, because the rows it feeds contain whatever the test put there.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any

import pytest
from graph_service.domain.knowledge.listing import ListingLayers, _build_list_knowledge_cypher

#: Fields a reader outside graph-service builds an answer from, with who needs each.
#:
#: Not "every column" — that would pin the projection's whole shape and fail on every legitimate
#: addition. These are the ones a KNOWN reader signs, keys or decides with, so dropping one breaks
#: a mechanism rather than a display.
_REQUIRED_BY_READERS: dict[str, str] = {
    "fqn": "every reader keys on it",
    "title": "the contradiction subject gate and the polarity check read titles only",
    "content_hash": (
        "ADR-071's verdict cache signs a pair with both entries' content_hash; without it "
        "every signature is a constant and no edit invalidates a cached verdict"
    ),
    "type": "the retention axis weights by entry type",
    "created_at": "the retention axis decays by age",
    "updated_at": "the curator orders and the UI renders it",
    "linked_count": "orphan detection is defined by it being zero",
}


def _filter_combinations() -> list[dict[str, Any]]:
    """Every shape of the builder's arguments, synthesised from its signature.

    `include_deleted` changes the projection (it adds `deleted_at`), so a projection assertion
    that ran one combination could pass on a builder that dropped a field in the other. The
    booleans are enumerated; everything else takes a neutral value.
    """
    signature = inspect.signature(_build_list_knowledge_cypher)
    booleans = [
        name for name, param in signature.parameters.items()
        if param.annotation in ("bool", bool)
    ]
    base: dict[str, Any] = {}
    for name, param in signature.parameters.items():
        annotation = param.annotation
        if annotation in ("bool", bool):
            base[name] = False
        elif annotation in ("ListingLayers", ListingLayers):
            base[name] = ListingLayers()
        elif annotation in ("int", int):
            base[name] = 0
        elif "list" in str(annotation):
            base[name] = []
        else:
            base[name] = ""

    combos = [dict(base)]
    for name in booleans:
        combos.append({**base, name: True})
    # Each layer a listing can read (`ListingLayers`) is a boolean too, one level down.
    layered = [n for n, p in signature.parameters.items() if p.annotation in ("ListingLayers", ListingLayers)]
    for name in layered:
        combos.extend({**base, name: ListingLayers(**{f.name: True})} for f in dataclasses.fields(ListingLayers))
    return combos


def test_the_combination_set_is_not_empty() -> None:
    """A parametrised gate over an empty set is a green test that checks nothing."""
    assert len(_filter_combinations()) >= 2


@pytest.mark.parametrize("field", sorted(_REQUIRED_BY_READERS))
def test_the_projection_asks_neo4j_for_the_field(field: str) -> None:
    for filters in _filter_combinations():
        page_cypher, _count = _build_list_knowledge_cypher(**filters)
        assert f"AS {field}" in page_cypher, (
            f"the paged listing does not project {field!r} under these filters "
            f"({ {k: v for k, v in filters.items() if v} }), and "
            f"{_REQUIRED_BY_READERS[field]} — a reader will get a silently absent key, not an "
            "error, because `_entry_from_row` only adds what the row contains"
        )


def test_the_count_query_is_not_expected_to_project_anything() -> None:
    """The control case: only the PAGE query carries fields, and asserting on both would make
    the test above pass for the wrong reason."""
    _page, count_cypher = _build_list_knowledge_cypher(**_filter_combinations()[0])
    assert "count(" in count_cypher.lower()
    assert "AS content_hash" not in count_cypher
