"""A page of one problem kind crosses every hop: MCP client → api-gateway → graph-service → store → back.

Only the store (Neo4j) is a double; the MCP gateway client, the gateway route, the servicer, the domain
function and the formatter are the real code. The double answers the way `GET_PROBLEMS_BY_KIND_CYPHER`
does — one row `{total, base_total, page}` with the page sliced at `$start..$end` over every problem it
holds — and `tests/unit/test_graph_service/test_a_kind_page_counts_every_problem.py` pins that shape on the
query text, so the double is checked against its producer.

What crosses: the offset and limit an agent asks for (down to the query's parameters), the kind's count
and the page (up to the page the agent reads). Before (defect
`knowledge/note/ef2e77f19f394e2590d162fc83a31638`) no offset existed on any hop, and the count was the
page's own length.

What this does NOT cover: the order and the count on a real Neo4j —
`tests/integration/test_a_kind_is_paged_through_every_problem_neo4j.py`.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any
from unittest.mock import patch

import pytest
from api_gateway.routes.quality import router
from fastapi import FastAPI
from graph_service.domain.quality import PROBLEMS_PAGE_MAX
from httpx import ASGITransport, AsyncClient
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools.formatters import format_problems

PID = "p1"
KIND = "python:S7503"
#: More than one page at the agent's own limit and not a multiple of it, so the last page is short.
PLANTED = 230


class _Store:
    """The problems of one kind, answered as the query answers them."""

    def __init__(self, n: int) -> None:
        self.rows = [
            {
                "source": "sonarqube", "severity": "low", "origin": "base", "origin_scope": PID,
                "message": "Use asynchronous features in this function.", "title": "",
                "file_path": f"tests/unit/test_{i:04d}.py", "line": 1, "rule": KIND,
                "entities": [], "package": None, "blast_radius": 0,
            }
            for i in range(n)
        ]
        self.asked: list[tuple[int, int]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        assert "rows[$start..$end] AS page" in cypher, "a query this double does not answer"
        self.asked.append((params["start"], params["end"]))
        page = self.rows[params["start"]:params["end"]]
        return [{"total": len(self.rows), "base_total": len(self.rows), "page": page}]


class _Audit:
    async def emit(self, **_row: Any) -> None:  # noqa: ANN401
        return None


def _client_over(store: _Store) -> AsyncHTTPClient:
    from graph_service.servicer import GraphServiceImpl

    service = GraphServiceImpl(repository=store, audit=_Audit())  # type: ignore[arg-type]

    class _Pool:
        class graph:  # noqa: N801 — mirrors `grpc_pool.graph`
            get_problems_by_kind = service.get_problems_by_kind

    app = FastAPI()
    app.state.grpc_pool = _Pool()
    app.include_router(router)
    client = AsyncHTTPClient(base_url="http://gateway")
    client._client = AsyncClient(transport=ASGITransport(app=app), base_url="http://gateway")  # noqa: SLF001
    return client


async def _page(client: AsyncHTTPClient, offset: int, limit: int) -> tuple[ET.Element, dict[str, Any]]:
    with patch("mcp_server.gateway_client.incoming_authorization", return_value="Bearer t"):
        data = await client.get_problems_by_kind(PID, KIND, page=(offset, limit))
    return ET.fromstring(format_problems(data)), data


@pytest.mark.asyncio
async def test_an_agent_reads_every_problem_of_a_kind_by_following_the_page() -> None:
    store = _Store(PLANTED)
    client = _client_over(store)

    seen: list[str] = []
    offset: int | None = 0
    while offset is not None:
        root, _ = await _page(client, offset, 100)
        assert int(root.attrib["total"]) == PLANTED, "every page names the kind's count, not its own"
        seen += [p.attrib["location"] for p in root.findall("problem")]
        more = root.find("more")
        offset = int(more.attrib["next_offset"]) if more is not None else None

    assert len(seen) == PLANTED and len(set(seen)) == PLANTED, (
        f"read {len(seen)} rows, {len(set(seen))} distinct, of {PLANTED}"
    )
    assert store.asked == [(0, 100), (100, 200), (200, 300)], store.asked


@pytest.mark.asyncio
async def test_a_page_past_the_ceiling_comes_back_named_with_the_page_it_read() -> None:
    store = _Store(PLANTED)
    client = _client_over(store)

    _, data = await _page(client, 0, 10_000)

    assert data["limit"] == PROBLEMS_PAGE_MAX
    assert store.asked == [(0, PROBLEMS_PAGE_MAX)]


@pytest.mark.asyncio
async def test_a_kind_with_nothing_says_so_at_every_hop() -> None:
    root, data = await _page(_client_over(_Store(0)), 0, 50)

    assert data["total"] == 0
    assert re.search(r"None found", ET.tostring(root, encoding="unicode"))
