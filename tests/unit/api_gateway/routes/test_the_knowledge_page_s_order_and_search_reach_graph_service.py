"""The Knowledge page's order and tag search reach graph-service (ADR-203).

The page used to sort the whole base and search its tags in the browser. It now holds one page at
a time, so both questions travel to the server — and a route that accepts a parameter but does not
put it on the wire answers every request with the default: a sort that does nothing, a tag search
that finds nothing, and no error anywhere. The sibling envelope gate executes the domain function
and cannot see this hop.
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.knowledge import list_knowledge

PID = "11111111-1111-1111-1111-111111111111"


def _request() -> MagicMock:
    body = {"entries": [], "total": 0, "by_type": {}, "base_total": 0}
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.list_knowledge = AsyncMock(
        return_value=type("R", (), {"json_payload": json.dumps(body)})(),
    )
    pool.state = AsyncMock()
    request = MagicMock()
    request.app.state.grpc_pool = pool
    request.state.user_id = "u-1"
    return request


def _sent(request: MagicMock) -> Any:
    call = request.app.state.grpc_pool.graph.list_knowledge.await_args
    assert call is not None, "the route never reached graph-service"
    return call.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("sort_by", ["updated_at", "created_at", "title", "type"])
@pytest.mark.parametrize("sort_desc", [True, False])
async def test_the_order_travels(sort_by: str, sort_desc: bool) -> None:
    request = _request()
    await list_knowledge(
        request, PID, limit=100, offset=200, sort_by=sort_by, sort_desc=sort_desc,  # type: ignore[arg-type]
    )
    sent = _sent(request)
    assert (sent.sort_by, sent.sort_desc) == (sort_by, sort_desc)
    assert (sent.limit, sent.offset) == (100, 200)


@pytest.mark.asyncio
async def test_the_tag_half_of_the_search_travels() -> None:
    request = _request()
    await list_knowledge(request, PID, name_match="gzip", match_tags=True, limit=100)
    sent = _sent(request)
    assert sent.name_match == "gzip"
    assert sent.match_tags is True


@pytest.mark.asyncio
async def test_a_caller_naming_nothing_sends_nothing() -> None:
    """The control: an agent's call carries no order and no tag search, so graph-service answers
    it exactly as before — newest first, titles only."""
    request = _request()
    await list_knowledge(request, PID, name_match="gzip", limit=50)
    sent = _sent(request)
    assert sent.sort_by == ""
    assert sent.match_tags is False


@pytest.mark.asyncio
async def test_every_tag_of_tags_all_travels_beside_any_of() -> None:
    """ADR-234, decision 9: `tags_all` is its own condition, not folded into `tags`."""
    request = _request()
    await list_knowledge(request, PID, tags="x", tags_all="defect, defect-status-open", limit=50)
    sent = _sent(request)
    assert list(sent.tags_all) == ["defect", "defect-status-open"]
    assert list(sent.tags) == ["x"]


@pytest.mark.asyncio
async def test_no_tags_all_sends_no_intersection() -> None:
    request = _request()
    await list_knowledge(request, PID, tags="x", limit=50)
    assert list(_sent(request).tags_all) == []
