"""Every key `list_knowledge` produces must survive the gateway hop (AF-30).

`response_model` is a filter, not documentation: a key graph-service returns and
`KnowledgeListResponse` does not declare is dropped between the two services, and nothing
fails while it happens. The sibling file `test_degraded_survives_the_gateway.py` records
three fields already eaten by this same hop. Pagination was the fourth, and it was live:

```
list_knowledge(name_match="budget", limit=2)  →  shown="2" total="6"
```

with no continuation offered, because `has_more` — the key the MCP renderer reads to decide
whether to print `next_offset` — never reached it. An agent was shown two of six entries and
told nothing about the other four.

## Why this gate runs the producer instead of listing the fields

A test that enumerates the expected keys is written by the same person who forgot one, so it
forgets the same key. Here the expected set is COMPUTED: the domain function is executed
against a fake repository over the scenarios that produce different envelopes, and whatever
it returns is what the schema must carry. A field added upstream fails this test on the day
it is added, without anyone remembering to update a list.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.knowledge.listing import ListingLayers, list_knowledge


class _FakeRepo:
    """Enough of a repository to let the domain function build its envelope."""

    def __init__(
        self,
        *,
        page_rows: list[dict[str, Any]],
        loose_total: int = 0,
        in_body: int = 0,
        tag_blobs: list[str] | None = None,
        tagged_rows: list[dict[str, Any]] | None = None,
        ticket_histories: int = 0,
    ) -> None:
        self._page_rows = page_rows
        # Matching entries a ticket's distillation wrote: counted only by a count that lets them in.
        self._ticket_histories = ticket_histories
        self._loose_total = loose_total
        self._in_body = in_body
        self._tag_blobs = tag_blobs or []
        self._tagged_rows = tagged_rows or []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        # Where the filtered word lives when no title carries it — the answer an empty
        # SINGLE-word page carries and no other shape does.
        if "AS in_body" in cypher:
            return [{"in_body": self._in_body, "tag_blobs": self._tag_blobs}]
        # By the parameter, not the loop variable: the producer renamed its own (BR-4.4c) and the double went deaf.
        if "IN $tag_json" in cypher:
            return self._tagged_rows
        # The type facets answer the listing's total since ADR-203: a full page stands for a
        # larger filter, an empty one for nothing.
        if "AS base" in cypher and "AS hits" in cypher:
            size = len(self._page_rows) + 4 if self._page_rows else 0
            return [{"type": "note", "base": size + 3, "hits": size}]
        if "count(k) AS total" in cypher:
            if "any(pos IN $name_positions" in cypher:
                return [{"total": self._loose_total}]
            history = 0 if "<> 'distill'" in cypher else self._ticket_histories
            return [{"total": len(self._page_rows) + 4 + history}]
        return self._page_rows


_ENTRY_ROW: dict[str, Any] = {
    "fqn": "p1::knowledge/note/a", "type": "note", "title": "response budget of the page",
    "format": "markdown", "tags": "[]", "created_at": "2026-08-01",
    "updated_at": "2026-08-01", "author_ids": "[]", "linked_count": 0,
}

#: The scenarios whose envelopes differ from each other. Each is a shape the REST edge has to
#: carry; the keys themselves are never spelled out here.
_SCENARIOS: tuple[tuple[str, dict[str, Any], _FakeRepo], ...] = (
    ("a full page", {"limit": 2}, _FakeRepo(page_rows=[_ENTRY_ROW, _ENTRY_ROW])),
    # The Knowledge page's own read (ADR-203): a named order, a search over titles or tags, a
    # page further down.
    (
        "the knowledge page's ordered, tag-searching page",
        {"limit": 1, "offset": 1, "name_match": "budget", "match_tags": True,
         "sort_by": "title", "sort_desc": False},
        _FakeRepo(page_rows=[_ENTRY_ROW]),
    ),
    ("an unpaginated read", {}, _FakeRepo(page_rows=[_ENTRY_ROW])),
    (
        "an empty multi-word page with a looser reading",
        {"name_match": "response budget", "limit": 20},
        _FakeRepo(page_rows=[], loose_total=7),
    ),
    # The shape this file did not have, and it is the commonest one the product answers.
    #
    # Measured across 225 transcripts: `list_knowledge(name_match=...)` carries 410 of 451
    # knowledge reads against 31 for `ask_question`, **75 % of those filters are a single
    # ordinary word**, and 120 of 415 real listings returned nothing. The keys that shape
    # produces — where the word DOES live — therefore appear in the answer to nearly a third
    # of all calls, and no scenario here made the producer emit them.
    #
    # This gate derives its expected keys from the producer, which is right and is why the
    # convention names it. But the SCENARIO LIST is hand-written, so a key that only exists
    # in an unlisted shape is invisible to it — the same registry problem one level up. Two
    # of its own three scenarios were paginated, and pagination is what it was written for.
    (
        "an empty single-word page whose word lives in bodies and tags",
        {"name_match": "agentmemory", "limit": 20},
        _FakeRepo(
            page_rows=[],
            in_body=27,
            tag_blobs=['["agentmemory-adoption"]'] * 5
            + ['["agentmemory-audit"]'] * 3,
        ),
    ),
    # The agent's own listing since CD-1: ticket history left out and counted.
    (
        "the agent's listing with ticket history left out",
        {"limit": 20, "layers": ListingLayers(exclude_ticket_history=True)},
        _FakeRepo(page_rows=[_ENTRY_ROW], ticket_histories=34),
    ),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "kwargs", "repo"), _SCENARIOS, ids=[s[0] for s in _SCENARIOS])
async def test_the_schema_declares_every_key_the_domain_returns(
    label: str, kwargs: dict[str, Any], repo: _FakeRepo,
) -> None:
    produced = await list_knowledge(repo, "p1", **kwargs)  # type: ignore[arg-type]
    declared = set(KnowledgeListResponse.model_fields)
    dropped = sorted(set(produced) - declared)
    assert not dropped, (
        f"{label}: KnowledgeListResponse would silently drop {dropped} on the way to "
        f"every REST and MCP caller"
    )


@pytest.mark.asyncio
async def test_pagination_survives_a_round_trip_through_the_model() -> None:
    """The defect end to end: a partial page must still say there is more.

    Model-level rather than route-level on purpose — the route adds authorisation and author
    enrichment, and neither is what dropped the field.
    """
    produced = await list_knowledge(
        _FakeRepo(page_rows=[_ENTRY_ROW, _ENTRY_ROW]),  # type: ignore[arg-type]
        "p1", limit=2,
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()

    assert round_tripped["has_more"] is True
    assert round_tripped["total"] == 6
    assert round_tripped["offset"] == 0
    assert round_tripped["limit"] == 2


@pytest.mark.asyncio
async def test_the_base_size_and_the_type_counts_survive_the_model() -> None:
    """ADR-203: the Knowledge page reads "N of M" and its type badges off these two keys.

    Round-tripped rather than merely declared: a schema can name a key and still deliver its
    default (knowledge/decision/6b26d93655c64f02a20e302f0b29bd58).
    """
    produced = await list_knowledge(
        _FakeRepo(page_rows=[_ENTRY_ROW, _ENTRY_ROW]),  # type: ignore[arg-type]
        "p1", limit=2, name_match="budget", match_tags=True,
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()

    assert round_tripped["base_total"] == 9
    assert round_tripped["by_type"] == {"note": 6}


@pytest.mark.asyncio
async def test_the_ticket_history_left_out_survives_the_model() -> None:
    """CD-1: the agent's listing says how many histories it left out — the value, not only the key."""
    produced = await list_knowledge(
        _FakeRepo(page_rows=[_ENTRY_ROW], ticket_histories=34),  # type: ignore[arg-type]
        "p1", limit=20, layers=ListingLayers(exclude_ticket_history=True),
    )

    assert KnowledgeListResponse(**produced).model_dump()["ticket_history_hidden"] == 34


@pytest.mark.asyncio
async def test_the_empty_page_explanation_survives_the_model() -> None:
    produced = await list_knowledge(
        _FakeRepo(page_rows=[], loose_total=7),  # type: ignore[arg-type]
        "p1", name_match="response budget", limit=20,
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()

    assert round_tripped["partial_total"] == 7
    assert round_tripped["name_words"] == ["response", "budget"]


@pytest.mark.asyncio
async def test_where_the_word_lives_survives_the_model() -> None:
    """The keys of the commonest empty answer, round-tripped rather than merely declared.

    Shipped, deployed and called before this test existed — and the live answer was unchanged,
    because the two keys were computed in graph-service, returned by the route, and removed by
    `KnowledgeListResponse` in between. The schema whose own docstring tells that story about
    `has_more` did it again to the next pair of fields.
    """
    produced = await list_knowledge(
        _FakeRepo(  # type: ignore[arg-type]
            page_rows=[],
            in_body=27,
            tag_blobs=['["agentmemory-adoption"]'] * 5 + ['["agentmemory-audit"]'] * 3,
        ),
        "p1", name_match="agentmemory", limit=20,
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()

    assert round_tripped["word_in_bodies"] == 27
    assert round_tripped["word_in_tags"] == [
        {"tag": "agentmemory-adoption", "entries": 5},
        {"tag": "agentmemory-audit", "entries": 3},
    ]


@pytest.mark.asyncio
async def test_a_word_that_lives_nowhere_carries_no_signpost() -> None:
    """The control: an honest zero must stay reachable through the model as well.

    "We know nothing about this" and "you asked the wrong surface" are different answers, and
    a schema that defaulted these to something non-zero would merge them at the last hop.
    """
    produced = await list_knowledge(
        _FakeRepo(page_rows=[], in_body=0),  # type: ignore[arg-type]
        "p1", name_match="flurbix", limit=20,
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()

    assert round_tripped["word_in_bodies"] == 0
    assert round_tripped["word_in_tags"] == []


@pytest.mark.asyncio
async def test_every_tag_the_hint_offers_is_a_tag_the_filter_would_return() -> None:
    """The check that would have caught this without anyone following the advice.

    The first version counted `tags CONTAINS "agentmemory"` — a substring, 10 entries — while
    `list_knowledge(tags=...)` matches a WHOLE tag, `\'"agentmemory"\'`, of which there were
    none: the real tags are `agentmemory-adoption`, `agentmemory-audit`, `audit-agentmemory`.
    Producer and consumer asked different questions about one field, inside one answer, and
    the hint sent its reader to a second zero. Session f2 found it by DOING what it said.

    So the rule, and it generalises past this hint: **any value a mechanism offers a caller to
    paste must be a value that mechanism would return something for.** Here it is mechanical —
    every named tag must appear whole in some entry's tag list.
    """
    blobs = ['["agentmemory-adoption","x"]'] * 5 + ['["audit-agentmemory"]'] * 2
    produced = await list_knowledge(
        _FakeRepo(page_rows=[], in_body=3, tag_blobs=blobs),  # type: ignore[arg-type]
        "p1", name_match="agentmemory", limit=20,
    )

    offered = [str(t["tag"]) for t in produced["word_in_tags"]]
    assert offered, "the hint offered nothing to act on where whole tags exist"
    for tag in offered:
        assert any(f'"{tag}"' in blob for blob in blobs), (
            f"the hint offers tags={tag!r}, and no entry carries that as a whole tag — "
            f"following the advice returns a second empty page"
        )
    assert "agentmemory" not in offered, (
        "the bare typed word is exactly the value that matched nothing; offering it back is "
        "the defect this test exists for"
    )


@pytest.mark.asyncio
async def test_the_tagged_entries_are_handed_over_not_recommended() -> None:
    """A hint to a SEARCHER is taken one time in six — so the entries travel, not the advice.

    Measured on this exact surface across 25 real empty listings that carried a diagnosis, a
    number and a next step: 4 took the hint, 7 left the base entirely, and **5 went and wrote a
    new entry** — a duplicate of what was lying beside them, under a different title, both then
    unreachable by the word people use. A failing filter does not only lose an answer.

    The boundary that measurement drew: a hint to an AUTHOR at write time is acted on, because
    they are already writing; a hint to a SEARCHER is not, because they have spent a turn and
    want an answer. So this hop must carry the entries themselves.
    """
    produced = await list_knowledge(
        _FakeRepo(  # type: ignore[arg-type]
            page_rows=[],
            in_body=27,
            tag_blobs=['["agentmemory-adoption"]'] * 5,
            tagged_rows=[{
                "fqn": "p1::knowledge/note/tagged", "title": "Adoption measured",
                "type": "note", "tags": '["agentmemory-adoption"]',
            }],
        ),
        "p1", name_match="agentmemory", limit=20,
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()

    assert round_tripped["entries_by_tag"], (
        "the tagged entries were computed and dropped at the hop — the reader gets advice "
        "again, and advice is taken one time in six"
    )
    assert round_tripped["entries_by_tag"][0]["title"] == "Adoption measured"
    # They are a DIFFERENT answer and must never be mistaken for the filter's own. Asserted on
    # `entries` rather than on `total`: this fake computes `len(page_rows) + 4` for every count
    # query, so a `total == 0` check here would be measuring the fixture's arithmetic.
    assert round_tripped["entries"] == []
    assert not ({e["fqn"] for e in round_tripped["entries_by_tag"]}
                & {e.get("fqn") for e in round_tripped["entries"]})


@pytest.mark.asyncio
async def test_a_page_that_was_never_asked_carries_no_signpost_at_all() -> None:
    """The shape where the hop FABRICATES a value: a non-empty page.

    The producer looks for the word elsewhere only when the page came back empty
    (`if entries or not word: return {}`), so on a page with rows it emits none of the
    signpost keys. `word_in_bodies: int = 0` in the schema then invents a zero, and a REST
    caller cannot tell it from the zero that means "we looked and the word is nowhere".

    Those are exactly the two sentences `knowledge/decision/528905664a…` forbids merging:
    *"We know nothing about this" and "you asked the wrong surface" must not become one
    sentence.* On the MCP path they stay apart because the renderer prints the hint only on
    an empty page; at this hop they became one integer.

    Measured 2026-09-10 through REST by a peer session:

        name_match=zzzznotaword   total=0    word_in_bodies=0   <- looked, honest zero
        name_match=knowledge      total=97   word_in_bodies=0   <- never looked
    """
    produced = await list_knowledge(
        _FakeRepo(page_rows=[_ENTRY_ROW], in_body=27),  # type: ignore[arg-type]
        "p1", name_match="response", limit=20,
    )

    assert "word_in_bodies" not in produced, (
        "the producer must not look for the word elsewhere when the page is non-empty — "
        "this test's premise is that it does not, and the fabrication happens downstream"
    )
    round_tripped = KnowledgeListResponse(**produced).model_dump()
    assert round_tripped["word_in_bodies"] is None, (
        "the gateway invented a count for a question nobody asked; absence must cross the "
        "hop as absence, or 'we did not look' reads as 'we looked and found none'"
    )


@pytest.mark.asyncio
async def test_the_honest_zero_is_produced_not_defaulted() -> None:
    """The other half, and the reason the schema cannot simply default to None.

    An empty page whose word lives nowhere is a page the producer DID examine, and its zero
    is a finding. If that zero exists only because a pydantic default supplied it, then
    making absence honest (the test above) would delete the finding — the two states would
    collapse into `None` together and the distinction would be lost in the other direction.

    So the zero has to be EMITTED by the component that looked. This is the producer side of
    "a metric that cannot be computed says so, and never reports zero": the one that CAN be
    computed must actually report it.
    """
    produced = await list_knowledge(
        _FakeRepo(page_rows=[], in_body=0),  # type: ignore[arg-type]
        "p1", name_match="flurbix", limit=20,
    )

    assert "word_in_bodies" in produced, (
        "an empty page WAS examined, so its zero is a measurement and must be emitted rather "
        "than left to a schema default that cannot tell it from 'not examined'"
    )
    assert produced["word_in_bodies"] == 0
