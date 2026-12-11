"""`ListKnowledgeTitles` reads a request exactly as `ListKnowledge` reads it (KR-54).

The narrow read is the listing's selection with three properties of each entry, so the one thing that can make the
two disagree is the servicer: a field `ListKnowledge` honours and `ListKnowledgeTitles` drops — or the reverse — and
"Most-read knowledge" names an entry the Knowledge page hides. Both RPCs read the request through one function,
`_listing_ask`; this file holds that the same request reaches the domain as the same ask on both roads, that a named
order nobody declared is refused on both, and that the narrow read asks for no review positions.

WHAT TURNS THESE RED: one RPC reading a request field the other does not; the narrow read calling `with_claims`; a
sort refused on one road and applied on the other.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import ListKnowledgeRequest
from graph_service.domain import visibility
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError, Status

#: Every field the listing reads, each away from its default, so a field one road drops changes the ask.
REQUEST = ListKnowledgeRequest(
    project_id="p-54", type="decision", include_deleted=True, caller_user_id="u-1", name_match="cache budget",
    tags=["kr-54", "measured"], tags_all=["kr-54", "df-2"], since="2026-11-01T00:00:00+00:00", limit=7, offset=3,
    branch="fix/x",
    repo_id="r-1", task_id="t-1", include_provisional=True, only_my_drafts=True, sort_by="title", sort_desc=True,
    match_tags=True, exclude_ticket_history=True,
)


def _servicer() -> GraphServiceImpl:
    repo = MagicMock()
    repo.query = AsyncMock(return_value=[])
    return GraphServiceImpl(repository=repo)


@pytest.mark.asyncio
async def test_one_request_is_one_ask_on_both_roads() -> None:
    servicer = _servicer()
    listed = AsyncMock(return_value={"entries": []})
    titled = AsyncMock(return_value={"entries": [{"fqn": "f", "title": "t", "type": "note"}]})
    claims = AsyncMock(return_value=[])
    with patch.object(knowledge_listing, "list_knowledge", listed), \
            patch.object(knowledge_listing, "list_knowledge_titles", titled), \
            patch("graph_service.knowledge_read_rpcs.claim_delivery.with_claims", claims):
        await servicer.list_knowledge(REQUEST)
        answer = await servicer.list_knowledge_titles(REQUEST)
        assert claims.await_count == 1, "only the listing asks for review positions"

    assert titled.await_args is not None and listed.await_args is not None
    (ask,) = titled.await_args.args[1:]
    read = listed.await_args.kwargs
    assert read == ask.arguments(), (
        f"the two RPCs read the same request differently: {set(read.items()) ^ set(ask.arguments().items())}"
    )
    assert ask.layers == knowledge_listing.ListingLayers(
        include_provisional=True, only_my_drafts=True, exclude_ticket_history=True,
    )
    assert json.loads(answer.json_payload) == {"entries": [{"fqn": "f", "title": "t", "type": "note"}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ["list_knowledge", "list_knowledge_titles"])
async def test_an_order_nobody_declared_is_refused_on_both_roads(road: str) -> None:
    servicer = _servicer()
    with patch.object(knowledge_listing, road, AsyncMock(return_value={"entries": []})) as domain, \
            pytest.raises(GRPCError) as refused:
        await getattr(servicer, road)(ListKnowledgeRequest(project_id="p-54", sort_by="relevance"))
    assert refused.value.status is Status.INVALID_ARGUMENT
    assert not domain.await_count


def test_the_ask_carries_what_a_reader_of_every_field_would_see() -> None:
    """A field the request carries and the ask does not would be read by neither road."""
    from graph_service.knowledge_read_rpcs import _listing_ask  # noqa: PLC0415

    ask = _listing_ask(REQUEST)
    expected: dict[str, Any] = {
        "project_id": "p-54", "entry_type": "decision", "include_deleted": True, "caller_user_id": "u-1",
        "name_match": "cache budget", "tags": ("kr-54", "measured"), "since": "2026-11-01T00:00:00+00:00",
        "limit": 7, "offset": 3, "line": visibility.ReaderLine(branch="fix/x", repo_id="r-1", task_id="t-1"),
        "sort_by": "title", "sort_desc": True, "match_tags": True,
    }
    assert {key: ask.arguments()[key] for key in expected} == expected
