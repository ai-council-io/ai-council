"""A plain delete can say what covers the entry better — every hop, or none.

`merge_knowledge` has stamped `merged_into` on its sources since the retirement marker
shipped. Merging explains **13 of 568** deletions on this base: the ordinary case is a plain
delete because something else says it better, and that had nowhere to be recorded. Session f2
hit it within an hour of the marker existing — they had retired a near-duplicate in favour of
a fuller entry, knew exactly which one, and the reader was told "no successor was recorded".

This walks the value from the tool an agent calls to the query that writes it. The convention
this repository has paid for four times says a supplied value dies silently at any hop that
does not name it, so the hops are asserted as a chain rather than trusted one at a time.
"""
from __future__ import annotations

import inspect


def test_the_tool_offers_it() -> None:
    from mcp_server.tools import knowledge_tool

    assert "superseded_by" in inspect.signature(knowledge_tool.delete_knowledge).parameters
    assert "superseded_by" in (knowledge_tool.delete_knowledge.__doc__ or ""), (
        "an argument no docstring explains is one no agent will pass"
    )


def test_the_client_sends_it() -> None:
    from mcp_server.gateway_client import AsyncHTTPClient as GatewayClient

    source = inspect.getsource(GatewayClient.delete_knowledge)
    assert "superseded_by" in inspect.signature(GatewayClient.delete_knowledge).parameters
    assert "params=" in source, "the value never reaches the request"


def test_the_route_accepts_it_and_forwards_it() -> None:
    from api_gateway.routes import knowledge as route

    source = inspect.getsource(route.delete_knowledge)
    assert "superseded_by" in inspect.signature(route.delete_knowledge).parameters
    assert "superseded_by=superseded_by" in source, "the route drops it before the RPC"


def test_the_contract_carries_it() -> None:
    """The typed hop — the one that eats a field with no error and no failing test."""
    from ai_council_proto.ai_council.graph.v1 import DeleteConventionRequest

    assert "superseded_by" in DeleteConventionRequest.__dataclass_fields__
    assert DeleteConventionRequest(superseded_by="p::knowledge/note/x").superseded_by


def test_the_servicer_passes_it_on() -> None:
    from graph_service.servicer import GraphServiceImpl

    assert "superseded_by=req.superseded_by" in inspect.getsource(
        GraphServiceImpl.delete_knowledge,
    )


def test_the_domain_writes_it_and_only_when_given() -> None:
    """Empty stays empty. A pointer that resolves to nothing reads as "go and find it",
    which is worse than the honest "no successor was recorded"."""
    from graph_service.domain.knowledge import lifecycle as knowledge_lifecycle

    # The head's deletion writes it; a deletion on the writer's branch keeps it on its tombstone (ADR-233), held on
    # Neo4j by tests/integration/test_a_deletion_from_a_branch_stays_on_the_branch_neo4j.py.
    source = inspect.getsource(knowledge_lifecycle._delete_the_head)  # noqa: SLF001
    assert "superseded_by" in inspect.signature(knowledge_lifecycle.delete_knowledge).parameters
    assert "if successor[0]:" in source, "an absent successor would be written as empty"
    assert "SET k.merged_into = $to" in source, (
        "it must land on the property the renderer already reads — one reader for both "
        "an absorbed entry and a superseded one"
    )
