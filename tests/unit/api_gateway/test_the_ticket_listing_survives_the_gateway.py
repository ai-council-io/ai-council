"""The Tickets page's listing crosses the gateway whole (ADR-203).

The route used to return the payload under a bare `dict[str, list[dict]]` annotation — a response
model too, as far as FastAPI is concerned — which would have refused a `total` outright. Now it has
an envelope model, and a model is a filter: a key graph-service returns and the model does not name
is dropped with no error. So the expected keys are DERIVED by executing the producer over the
shapes its answer takes, never listed here; and the values are round-tripped, because declaring a
key is not carrying its value (knowledge/decision/6b26d93655c64f02a20e302f0b29bd58).
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.tickets import list_tickets as list_route
from api_gateway.schemas.tickets import TicketListResponse
from graph_service.domain.tickets import list_tickets


class _Repo:
    def __init__(self, rows: list[dict[str, Any]], total: int) -> None:
        self._rows = rows
        self._total = total

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if "AS total" in cypher:
            return [{"total": self._total}]
        if "AS tickets" in cypher:
            return [{"status": "Open", "base": self._total, "tickets": self._total}]
        return self._rows


_ROW = {"fqn": "p::ticket/github/53368", "external_id": "53368", "subject": "Organizations"}

_SHAPES: tuple[tuple[str, dict[str, Any], _Repo], ...] = (
    ("a first page of a larger filter", {"limit": 1}, _Repo([_ROW], 4_126)),
    ("a page further down, by number", {"limit": 1, "offset": 234, "query": "#53368"}, _Repo([_ROW], 1)),
    ("an empty search", {"query": "nothing-matches", "status": "Open"}, _Repo([], 0)),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "kwargs", "repo"), _SHAPES, ids=[s[0] for s in _SHAPES])
async def test_the_envelope_declares_every_key_the_domain_returns(
    label: str, kwargs: dict[str, Any], repo: _Repo,
) -> None:
    produced = await list_tickets(repo, "p", **kwargs)  # type: ignore[arg-type]
    dropped = sorted(set(produced) - set(TicketListResponse.model_fields))
    assert not dropped, f"{label}: TicketListResponse would drop {dropped} on the way to the page"


@pytest.mark.asyncio
async def test_the_total_and_the_statuses_reach_the_page() -> None:
    produced = await list_tickets(_Repo([_ROW], 4_126), "p", limit=1)  # type: ignore[arg-type]
    carried = TicketListResponse(**produced).model_dump()
    assert carried["total"] == 4_126
    assert carried["base_total"] == 4_126
    assert carried["has_more"] is True
    assert carried["statuses"] == [{"status": "Open", "tickets": 4_126}]
    assert carried["tickets"] == [_ROW]


@pytest.mark.asyncio
async def test_the_route_puts_the_page_and_the_search_on_the_wire() -> None:
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.list_tickets = AsyncMock(
        return_value=type("R", (), {"json_payload": json.dumps({"tickets": [], "total": 0})})(),
    )
    request = MagicMock()
    request.app.state.grpc_pool = pool
    await list_route(
        request, "p", source_id="", limit=100, offset=200, q="#53368", status_filter="Open",
    )
    called = pool.graph.list_tickets.await_args
    assert called is not None
    sent = called.args[0]
    assert (sent.limit, sent.offset, sent.query, sent.status) == (100, 200, "#53368", "Open")
