"""The gateway's half of AF-381: a label asked for must arrive in the Qdrant payload filter.

The MCP-side test proves the tool STOPPED dropping `label`. It cannot prove the gateway does
anything with it — the tool's fake client answers for the whole rest of the chain. This is the
next hop, checked where a dropped field would otherwise fail in silence: the vector request is
built here, and a filter key that never reaches it produces a full page of unfiltered results,
which looks like a working search.

Two levels are exercised on purpose, because each is blind to the other's defect. The first two
tests call `_search_collection`, where the filter is COMPOSED. The fan-out test calls the ROUTE,
where the filter is DISTRIBUTED across collections — a mutation dropping the label there left a
`_search_collection`-level test green, since "a function given a label uses it" is not something
a defect can contradict.

Both assert on the vector REQUEST rather than on the response: a test reading the response would
pass against a stub that ignores the filter entirely.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_shared.embedding_model import DEFAULT_MODEL


class _Pool:
    """Records the vector request instead of answering it."""

    def __init__(self) -> None:
        self.vector = AsyncMock()
        self.vector.search = AsyncMock(return_value=_EmptyResponse())

    @property
    def last_request(self) -> Any:
        assert self.vector.search.await_args is not None
        return self.vector.search.await_args.args[0]


class _EmptyResponse:
    results: list[Any] = []
    #: What a real answer names (ADR-199); the page orders by it.
    model: str = DEFAULT_MODEL.name


@pytest.mark.asyncio
async def test_a_label_becomes_a_payload_filter_key() -> None:
    from api_gateway.routes.search import _search_collection

    pool = _Pool()
    await _search_collection(pool, "code_elements", "repository", 10, "p-1", "Class")

    assert pool.last_request.filter == {"project_id": "p-1", "label": "Class"}


@pytest.mark.asyncio
async def test_no_label_leaves_the_tenant_filter_alone() -> None:
    """CONTROL, and it guards the mistake that would empty every unfiltered search.

    Qdrant matches payload values on equality, so a `label: ""` key would match no point at
    all. The `project_id` half must survive untouched — it is what stops a semantic search
    reading another project's entities, so a change here has a tenancy consequence, not only
    a relevance one.
    """
    from api_gateway.routes.search import _search_collection

    pool = _Pool()
    await _search_collection(pool, "code_elements", "repository", 10, "p-1")

    assert pool.last_request.filter == {"project_id": "p-1"}


@pytest.mark.asyncio
async def test_the_label_travels_to_every_collection_of_a_fan_out() -> None:
    """A semantic search with `collection="all"` fans out concurrently.

    Threading the filter into only the first task would leave three of four collections
    unfiltered — the same shape as the convention-branch plumbing defect, where a field
    reached one path of a multi-path call.

    This drives the ROUTE, not `_search_collection`. The first version looped over the
    collections calling `_search_collection` itself, and a mutation that dropped the label
    from the route's fan-out left it GREEN — it was asserting that a function given a label
    uses it, which no defect can contradict. The fan-out is composed in the route, so the
    route is the only place it can be observed.
    """
    from api_gateway.routes.search import (
        VECTOR_COLLECTIONS,
        CollectionFilter,
        semantic_search,
    )

    pool = _Pool()
    # Typed `Any`: the handler wants a Starlette `Request`, and the only attribute it
    # touches is `app.state.grpc_pool`. Building a real one would add a server to a test
    # about a filter key.
    request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(grpc_pool=pool)))

    # Every defaulted parameter is passed explicitly: calling the handler directly bypasses
    # FastAPI's dependency resolution, so an omitted one arrives as the `Query(...)` object
    # itself and fails later with a type error that looks nothing like the real subject.
    await semantic_search(
        request,
        "p-1",
        q="repository",
        collection=CollectionFilter.ALL,
        limit=10,
        label="Endpoint",
    )

    sent = [call.args[0] for call in pool.vector.search.await_args_list]
    assert len(sent) == len(VECTOR_COLLECTIONS), "the fan-out did not reach every collection"
    assert all(r.filter.get("label") == "Endpoint" for r in sent), [
        (r.collection_name, dict(r.filter)) for r in sent
    ]


def test_the_route_declares_the_label_parameter() -> None:
    """The route is the hop where a query parameter is DECLARED.

    Without a declaration FastAPI drops `?label=` before the handler sees it, and the client
    below would be sending a parameter into a void — the failure this whole item is about,
    one layer down and equally quiet.
    """
    import inspect

    from api_gateway.routes.search import semantic_search

    assert "label" in inspect.signature(semantic_search).parameters
