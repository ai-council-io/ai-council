"""CD-1: a listing leaves out what a ticket's distillation wrote when its reader asks it to, and says
how many it left out.

The mark is the one every surface already reads as history (R-KR-47): `provenance_source = distill`,
the value `claim_delivery.HISTORY_CYPHER` selects on. The page, its count and its type facets apply
the same filter — a `total` counted under another filter than the page would promise entries the
page never shows — and the left-out entries are counted over the whole filter, never over the page.
Not asking keeps the listing exactly as it was: the Knowledge page and every other reader ask nothing.

Measured on keycloak-bench before this (`knowledge/note/1635132d283a4998b1b42301b36887d4`): of 1 969
titles `list_knowledge` showed agents over nine runs, 1 708 were ticket histories; 4 were opened.

WHAT TURNS THESE RED: the filter missing from the page, the count or the facets; the filter applied
when nobody asked; a different mark than the one history is delivered by; the left-out count missing,
taken from the page, or not reaching the response; an empty page handing over, or counting, the
histories its listing left out (found live on keycloak 2026-11-10: `CIMD` handed over three).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.claim_delivery import HISTORY_CYPHER
from graph_service.domain.knowledge.listing import (
    ListingLayers,
    _build_list_knowledge_cypher,
    _build_type_facets_cypher,
    list_knowledge,
)
from graph_service.domain.provenance import SOURCE_DISTILL

PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
LEAVE_OUT = ListingLayers(exclude_ticket_history=True)
CLAUSE = f"coalesce(k.provenance_source, '') <> '{SOURCE_DISTILL}'"
FILTER: dict[str, Any] = {"include_deleted": False, "name_match": "", "tags": [], "since": ""}


def _page_and_count(layers: ListingLayers) -> tuple[str, str]:
    return _build_list_knowledge_cypher(entry_type=None, limit=50, offset=0, layers=layers, **FILTER)


class TestTheFilter:
    def test_the_page_its_count_and_its_facets_apply_it(self) -> None:
        page, count = _page_and_count(LEAVE_OUT)
        facets = _build_type_facets_cypher(layers=LEAVE_OUT, **FILTER)

        for cypher in (page, count, facets):
            assert CLAUSE in cypher, cypher

    def test_nobody_asking_means_no_filter(self) -> None:
        page, count = _page_and_count(ListingLayers())
        facets = _build_type_facets_cypher(layers=ListingLayers(), **FILTER)

        for cypher in (page, count, facets):
            assert CLAUSE not in cypher

    def test_it_reads_the_mark_history_is_delivered_by(self) -> None:
        assert "k.provenance_source = $distill" in HISTORY_CYPHER
        assert SOURCE_DISTILL == "distill"


def _store(*, everything: int, without_history: int) -> AsyncMock:
    """A store answering the listing's aggregations the way Neo4j would over `everything` entries of
    which `everything - without_history` are histories: under the filter, only the rest."""

    async def query(cypher: str, **_params: object) -> list[dict[str, Any]]:
        size = without_history if CLAUSE in cypher else everything
        if "AS base" in cypher:
            return [{"type": "note", "base": size, "hits": size}]
        if "AS total" in cypher:
            return [{"total": size}]
        return []

    repo = AsyncMock()
    repo.query.side_effect = query
    return repo


class TestTheCount:
    @pytest.mark.asyncio
    async def test_it_says_how_many_it_left_out_over_the_whole_filter(self) -> None:
        listed = await list_knowledge(_store(everything=40, without_history=6), PID, limit=5, layers=LEAVE_OUT)

        assert listed["total"] == 6
        assert listed["ticket_history_hidden"] == 34

    @pytest.mark.asyncio
    async def test_a_reader_who_did_not_ask_is_told_nothing_was_left_out(self) -> None:
        listed = await list_knowledge(_store(everything=40, without_history=6), PID, limit=5)

        assert listed["total"] == 40
        assert listed["ticket_history_hidden"] == 0


def _empty_page_store() -> AsyncMock:
    """A store whose only entries carrying the word are ticket histories: one tagged with it, two with it
    in their body — answering the empty page's two signposts the way Neo4j would under `$with_history`."""

    async def query(cypher: str, **params: object) -> list[dict[str, Any]]:
        with_history = params.get("with_history", True)
        if "AS in_body" in cypher:
            return [{"in_body": 2 if with_history else 0, "tag_blobs": ['["cimd"]'] if with_history else []}]
        if "IN $tag_json" in cypher:
            return [{"fqn": "p::knowledge/note/h", "title": "Ticket #1: CIMD", "type": "note", "tags": '["cimd"]'}]
        if "AS base" in cypher:
            return [{"type": "note", "base": 0, "hits": 0}]
        if "AS total" in cypher:
            return [{"total": 0 if CLAUSE in cypher else 3}]
        return []

    repo = AsyncMock()
    repo.query.side_effect = query
    return repo


class TestTheEmptyPage:
    @pytest.mark.asyncio
    async def test_it_neither_hands_over_nor_counts_the_histories_it_left_out(self) -> None:
        listed = await list_knowledge(_empty_page_store(), PID, name_match="cimd", limit=5, layers=LEAVE_OUT)

        assert listed["ticket_history_hidden"] == 3
        assert listed.get("entries_by_tag", []) == [], "a history was handed over by its tag"
        assert listed.get("word_in_bodies", 0) == 0, "the histories' bodies were counted"

    @pytest.mark.asyncio
    async def test_a_reader_who_did_not_ask_is_handed_them_as_before(self) -> None:
        listed = await list_knowledge(_empty_page_store(), PID, name_match="cimd", limit=5)

        assert [e["title"] for e in listed["entries_by_tag"]] == ["Ticket #1: CIMD"]
        assert listed["word_in_bodies"] == 2
