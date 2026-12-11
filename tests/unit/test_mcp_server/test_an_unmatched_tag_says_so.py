"""A tag filter that matches nothing says so — on the empty page, and on the full one.

Production, 2026-09-22 (an agent's report on System Health): `list_knowledge(tags="ретро,…")`
came back empty, and nothing in the answer said why. Every tag in that project is written in
Latin letters, so a Cyrillic tag could never match — but `name_match` has three signposts for an
empty page (where the word lives instead, which alphabet the titles are in, which branch hides a
match) and `tags` had none. The reader could not tell "the base knows nothing about retros" from
"there is no such tag".

`tags` is ANY-of, which makes the full page the sharper case: with `tags="ретро,measured"` the
page is full of `measured` entries, and nothing says `ретро` matched nothing at all. That is the
AF-342 lesson a second time — a signpost armed only for the empty page is silent where the reader
is most certain — so this one is checked on the FULL page first.

What the signal carries, per tag that no live entry carries:
  * the tags that CONTAIN it (a typed `agentmemory` against the real `agentmemory-audit`), because
    the filter compares whole tags and the near miss is the commonest cause;
  * when the tag is written in an alphabet no tag of the project uses, that fact, and the project's
    commonest tags — the only vocabulary that can answer.

The producer is driven over a fake store that keeps tags the way graph-service does (a JSON string
per entry) and answers the two queries with the same `CONTAINS` semantics, so a producer that
compares tags differently from the listing filter gets a different answer here.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.knowledge.listing import _tags_nobody_carries, list_knowledge
from mcp_server.tools.knowledge_tool import _format_knowledge_list

from tests.knowledge_modules import knowledge_namespace

#: The tags of the project's live entries, stored as graph-service stores them.
_STORE = [
    json.dumps(["measured", "mcp-server"]),
    json.dumps(["measured", "agentmemory-audit"]),
    json.dumps(["agentmemory-audit", "retro"]),
    json.dumps(["audit-agentmemory"]),
    json.dumps(["measured"]),
]


class _Store:
    """Answers the two tag queries over `_STORE`; everything else finds nothing."""

    def __init__(self, blobs: list[str]) -> None:
        self.blobs = blobs
        self.asked: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "AS carriers" in cypher:
            self.asked.append("carriers")
            # The listing filter's own test: one of the tag's needles is a substring of the blob.
            return [
                {
                    "tag": t["tag"],
                    "carriers": sum(1 for b in self.blobs if any(n in b for n in t["needles"])),
                }
                for t in params["tag_needles"]
            ]
        if "AS tag_blob" in cypher:
            self.asked.append("vocabulary")
            return [{"tag_blob": b} for b in self.blobs]
        return []


async def _produce(tags: list[str]) -> tuple[dict[str, Any], _Store]:
    store = _Store(_STORE)
    return await _tags_nobody_carries(cast("Any", store), "p", tags, caller_user_id="u"), store


async def test_a_tag_in_an_alphabet_no_tag_here_uses_is_named_with_the_vocabulary() -> None:
    produced, _ = await _produce(["ретро"])

    block = produced["tags_unmatched"]
    assert block["tags"] == [{"tag": "ретро", "near": []}]
    assert block["scripts_absent"] == ["cyrillic"], (
        "the cause is the alphabet, and only a reader told so stops rewording in it"
    )
    assert block["common"][:2] == [
        {"tag": "measured", "entries": 3}, {"tag": "agentmemory-audit", "entries": 2},
    ], "the commonest tags, most carried first — the vocabulary that can answer"


async def test_an_unmatched_tag_names_the_tags_that_contain_it() -> None:
    produced, _ = await _produce(["agentmemory", "measured"])

    block = produced["tags_unmatched"]
    assert block["tags"] == [{"tag": "agentmemory", "near": [
        {"tag": "agentmemory-audit", "entries": 2}, {"tag": "audit-agentmemory", "entries": 1},
    ]}], "only the tag that matched nothing is reported, with the tags that contain it"
    assert block["scripts_absent"] == []
    assert block["common"] == [], (
        "a named near miss is the answer; the whole vocabulary on top of it is noise"
    )


async def test_every_tag_carried_costs_one_query_and_says_nothing() -> None:
    produced, store = await _produce(["measured", "retro"])

    assert produced == {}, "control: both tags are carried, so there is nothing to report"
    assert store.asked == ["carriers"], "and the vocabulary is not read to stay silent"


async def test_the_listing_itself_reports_it() -> None:
    """Driven through `list_knowledge`, not the helper: a helper nobody calls passes every test of
    the helper (AF-342 measured exactly that — the call deleted, 1 141 tests still green)."""
    store = _Store(_STORE)

    result = await list_knowledge(cast("Any", store), "p", tags=["ретро"], caller_user_id="u")

    assert result["entries"] == [], "control: the fake store lists nothing"
    assert result["tags_unmatched"]["tags"] == [{"tag": "ретро", "near": []}]


async def test_the_signal_survives_the_gateway_hop() -> None:
    """Derived from the producer's output: a schema is a filter, and this hop has eaten four keys."""
    produced, _ = await _produce(["ретро"])

    missing = sorted(set(produced) - set(KnowledgeListResponse.model_fields))
    assert not missing, f"graph-service returns keys the gateway schema drops: {missing}"
    survived = KnowledgeListResponse.model_validate({"entries": [], **produced})
    assert survived.model_dump()["tags_unmatched"] == produced["tags_unmatched"], (
        "declared is not enough — the value must come through whole"
    )


def _page(extra: dict[str, Any], *, entries: int) -> dict[str, Any]:
    rows = [
        {
            "fqn": f"p::knowledge/note/{n}", "title": f"entry {n}", "type": "note",
            "tags": ["measured"], "format": "markdown", "linked": 1,
        }
        for n in range(entries)
    ]
    return {"entries": rows, "total": entries, "has_more": False, **extra}


_UNMATCHED = {
    "tags_unmatched": {
        "tags": [{"tag": "ретро", "near": []}],
        "scripts_absent": ["cyrillic"],
        "common": [{"tag": "measured", "entries": 3}, {"tag": "agentmemory-audit", "entries": 2}],
    },
}


def test_a_full_page_names_the_tag_that_matched_nothing() -> None:
    """The branch that matters most: `tags` is ANY-of, so the rows here came from OTHER tags."""
    rendered = _format_knowledge_list(_page(_UNMATCHED, entries=3))

    assert 'tags_unmatched="1"' in rendered, "the header carries it for a caller reading attributes"
    assert "<tags_unmatched" in rendered
    assert "ретро" in rendered and "Cyrillic" in rendered
    assert "measured (3)" in rendered, "the vocabulary that can answer is named, with its weight"


def test_an_empty_page_says_it_too() -> None:
    rendered = _format_knowledge_list(_page(_UNMATCHED, entries=0))

    assert "<tags_unmatched" in rendered
    assert "ретро" in rendered and "measured (3)" in rendered


def test_a_near_miss_is_named_as_the_tags_that_contain_the_word() -> None:
    rendered = _format_knowledge_list(_page({"tags_unmatched": {
        "tags": [{"tag": "agentmemory", "near": [{"tag": "agentmemory-audit", "entries": 2}]}],
        "scripts_absent": [], "common": [],
    }}, entries=0))

    assert "agentmemory-audit (2)" in rendered
    assert "Cyrillic" not in rendered, "control: no alphabet was missing here"


@pytest.mark.parametrize("entries", [0, 3])
def test_quiet_without_the_signal(entries: int) -> None:
    """The input on which a renderer that always prints answers wrongly."""
    rendered = _format_knowledge_list(_page({}, entries=entries))

    assert "tags_unmatched" not in rendered


def test_the_delivery_predicate_is_the_one_every_delivery_read_carries() -> None:
    """A signpost that counts what delivery hides promises a shelf that is not there."""
    for name in ("_TAG_CARRIERS_CYPHER", "_TAG_VOCABULARY_CYPHER"):
        cypher = str(knowledge_namespace()[name])
        assert knowledge_queries._DELIVERY_FILTER in cypher, f"{name} does not carry the delivery predicate"  # noqa: SLF001
