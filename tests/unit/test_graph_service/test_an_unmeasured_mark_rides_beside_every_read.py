"""HK-D25 rule 8 at the producer: the mark "the writer's branch was not measured" rides beside every entry a read hands
over — the Read hook and the brief (`claim_delivery.deliver`), `get_knowledge` and the listing (`with_claims`) — from
ONE place, `claim_delivery.beside_entries`, beside ticket history and uncommitted work; and the listing finds the set
of marked entries on request, so what is too widely visible can be found and moved.

WHAT TURNS THESE RED: `beside_entries` not asking for the mark, asking for it about entries the delivery did not name,
or reporting it for an entry without one; the listing ignoring the filter, or applying it unasked; the servicer or the
proto losing the ask.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import ListKnowledgeRequest
from graph_service.domain import claim_delivery
from graph_service.domain.held import LINE_UNMEASURED
from graph_service.domain.knowledge.listing import ListingLayers, _build_list_knowledge_cypher
from graph_service.knowledge_read_rpcs import _listing_layers

REASON = "this client names no session, so no reading of a working tree can be tied to it"


class _Graph:
    """Answers each statement `beside_entries` sends by the marker comment that names it; records what was asked."""

    def __init__(self, marked: dict[str, str]) -> None:
        self.marked = marked
        self.asked: list[tuple[str, list[str]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        fqns = list(params.get("fqns") or [])
        self.asked.append((cypher, fqns))
        if "claim-delivery:line-unmeasured" in cypher:
            return [{"fqn": fqn, "reason": self.marked[fqn]} for fqn in fqns if fqn in self.marked]
        return []


class TestBesideEveryEntry:
    @pytest.mark.asyncio
    async def test_a_marked_entry_carries_its_reason_and_an_unmarked_one_nothing(self) -> None:
        graph = _Graph({"k/plan": REASON})

        beside = await claim_delivery.beside_entries(graph, ["k/plan", "k/design"])  # type: ignore[arg-type]

        assert beside["k/plan"][LINE_UNMEASURED] == REASON
        assert "k/design" not in beside, "an entry its writer measured has nothing said beside it"

    @pytest.mark.asyncio
    async def test_the_mark_is_asked_about_the_named_entries_in_one_statement(self) -> None:
        graph = _Graph({})

        await claim_delivery.beside_entries(graph, ["k/a", "k/b", "k/a"])  # type: ignore[arg-type]

        asked = [fqns for cypher, fqns in graph.asked if "claim-delivery:line-unmeasured" in cypher]
        assert asked == [["k/a", "k/b"]], "one statement over the delivery's own addresses, each once"

    def test_the_statement_reads_the_property_the_write_stamps(self) -> None:
        cypher = claim_delivery.LINE_UNMEASURED_CYPHER
        assert f"k.{LINE_UNMEASURED} IS NOT NULL" in cypher
        assert "k.fqn IN $fqns" in cypher

    @pytest.mark.asyncio
    async def test_attach_puts_it_on_the_entry_a_reader_gets(self) -> None:
        beside = await claim_delivery.beside_entries(_Graph({"k/plan": REASON}), ["k/plan"])  # type: ignore[arg-type]
        attached = claim_delivery.attach_claims([{"fqn": "k/plan"}], {}, keep_archived=True, beside=beside)

        assert attached[0][LINE_UNMEASURED] == REASON


class TestTheListingFindsTheMarkedSet:
    @staticmethod
    def _build(layers: ListingLayers) -> tuple[str, str]:
        return _build_list_knowledge_cypher(  # type: ignore[call-arg]
            entry_type="", include_deleted=False, name_match="", tags=[], since="", limit=20, offset=0,
            layers=layers,
        )

    def test_asked_it_lists_only_marked_entries_in_page_and_count(self) -> None:
        page, count = self._build(ListingLayers(only_line_unmeasured=True, include_held=True))
        assert f"k.{LINE_UNMEASURED} IS NOT NULL" in page
        assert f"k.{LINE_UNMEASURED} IS NOT NULL" in count

    def test_unasked_it_narrows_nothing(self) -> None:
        from graph_service.domain.knowledge.project_scope import project_knowledge

        page, count = self._build(ListingLayers())
        proof = project_knowledge()
        assert f"k.{LINE_UNMEASURED} IS NOT NULL" not in page.replace(proof, "") + count.replace(proof, "")


def test_the_servicer_reads_the_ask_off_the_wire() -> None:
    asked = _listing_layers(ListKnowledgeRequest(project_id="p", only_line_unmeasured=True, include_held=True))
    assert (asked.only_line_unmeasured, asked.include_held) == (True, True)
    assert _listing_layers(ListKnowledgeRequest(project_id="p")).only_line_unmeasured is False
