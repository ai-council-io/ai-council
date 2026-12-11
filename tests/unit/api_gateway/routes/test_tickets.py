"""Tests for the read-only ticket projection REST surface (ADR-056).

A thin proxy onto graph-service's ticket domain RPCs. Built with the prod
``GLOBAL_DEPENDENCIES`` so the UUID edge-guard runs — ``project_id`` is a real
UUID. The RBAC project gate is applied at ``include_router`` time in ``main.py``
(not in the router), so it is out of scope here.

## What moved out of this file, and why it had to

Until ADR-078 this router held the Cypher, so these tests were where the ticket
PROJECTION was specified: which JSON props get parsed back into arrays, that the
detail read folds in the distilled note, that a garbled prop degrades instead of
500-ing. Those are facts about the graph, and they now live with the query in
``tests/unit/test_graph_service/test_tickets_domain.py`` — including the one this
file could never have asserted, because the gateway had no way to know it was
missing: the note fold carries the knowledge visibility predicate, so a deleted
or foreign draft note is not folded in at all.

What is left here is what a proxy is answerable for: the RPC it calls, the
arguments it passes, and what it turns an absent answer into.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.tickets import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

_PID = "22222222-2222-2222-2222-222222222222"
_BASE = f"/api/v1/projects/{_PID}/tickets"


class _Json:
    """What a DomainJsonResponse looks like on the wire."""

    def __init__(self, payload: object) -> None:
        self.json_payload = json.dumps(payload)


def _ticket_values(external_id: str = "42") -> dict[str, object]:
    return {
        "fqn": f"{_PID}::ticket/redmine/{external_id}",
        "external_id": external_id,
        "source_id": "redmine",
        "subject": "Login is broken",
        "status": "New",
        "url": "https://redmine.example/issues/42",
        "distill_state": "distilled",
    }


def _make_app(
    *,
    listed: list[dict[str, object]] | None = None,
    detail: dict[str, object] | None = None,
    attachments: dict[str, object] | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    graph = AsyncMock()
    graph.list_tickets = AsyncMock(return_value=_Json({"tickets": listed or []}))
    graph.get_ticket_detail = AsyncMock(return_value=_Json({"ticket": detail}))
    graph.get_ticket_attachments = AsyncMock(
        return_value=_Json(
            attachments or {"found": False, "attachments": [], "provider": ""},
        ),
    )
    pool.graph = graph
    app.state.grpc_pool = pool
    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        follow_redirects=False,
    )


@pytest.mark.asyncio
class TestList:
    async def test_lists_tickets(self) -> None:
        app, pool = _make_app(listed=[_ticket_values()])
        async with await _client(app) as c:
            resp = await c.get(_BASE)
        assert resp.status_code == 200
        tickets = resp.json()["tickets"]
        assert len(tickets) == 1
        assert tickets[0]["external_id"] == "42"
        assert tickets[0]["subject"] == "Login is broken"
        req = pool.graph.list_tickets.await_args.args[0]
        assert req.project_id == _PID
        assert req.limit == 200
        assert req.source_id == ""

    async def test_empty(self) -> None:
        app, _ = _make_app(listed=[])
        async with await _client(app) as c:
            resp = await c.get(_BASE)
        assert resp.status_code == 200
        # The envelope is a model since ADR-203: an empty page still says how much the filter holds.
        body = resp.json()
        assert body["tickets"] == []
        assert (body["total"], body["base_total"], body["has_more"], body["statuses"]) == (
            0, 0, False, [],
        )

    async def test_source_filter_and_limit_reach_the_domain(self) -> None:
        app, pool = _make_app(listed=[_ticket_values()])
        async with await _client(app) as c:
            resp = await c.get(_BASE, params={"source_id": "redmine", "limit": 50})
        assert resp.status_code == 200
        req = pool.graph.list_tickets.await_args.args[0]
        assert req.source_id == "redmine"
        assert req.limit == 50

    async def test_the_page_the_search_and_the_status_reach_the_domain(self) -> None:
        """ADR-203: the wire names are `offset`, `q` and `status`."""
        app, pool = _make_app(listed=[_ticket_values()])
        async with await _client(app) as c:
            resp = await c.get(
                _BASE, params={"limit": 100, "offset": 200, "q": "#53368", "status": "Closed"},
            )
        assert resp.status_code == 200
        req = pool.graph.list_tickets.await_args.args[0]
        assert (req.limit, req.offset, req.query, req.status) == (100, 200, "#53368", "Closed")

    async def test_an_unreachable_graph_service_answers_503(self) -> None:
        """The error paths read `fastapi.status`: a query parameter named `status` shadowed it,
        and this answer was an AttributeError — a 500 with no cause (ADR-203)."""
        app, pool = _make_app()
        pool.graph.list_tickets = AsyncMock(side_effect=RuntimeError("graph-service is unavailable"))
        async with await _client(app) as c:
            resp = await c.get(_BASE, params={"status": "Open"})
        assert resp.status_code == 503
        assert resp.json()["detail"] == "graph-service is unavailable"

    async def test_malformed_project_id_404(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/not-a-uuid/tickets")
        assert resp.status_code == 404
        pool.graph.list_tickets.assert_not_awaited()


@pytest.mark.asyncio
class TestDetail:
    async def test_returns_single_ticket(self) -> None:
        vals = _ticket_values("7")
        vals["description"] = "Steps to reproduce ..."
        app, pool = _make_app(detail=vals)
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/7")
        assert resp.status_code == 200
        body = resp.json()
        assert body["external_id"] == "7"
        assert body["description"] == "Steps to reproduce ..."
        req = pool.graph.get_ticket_detail.await_args.args[0]
        assert req.external_id == "7"
        assert req.project_id == _PID

    async def test_not_found_404(self) -> None:
        app, _ = _make_app(detail=None)
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/999")
        assert resp.status_code == 404

    async def test_the_readers_identity_goes_with_the_request(self) -> None:
        """The note folded into a ticket is knowledge, and knowledge is per-reader.

        Load-bearing rather than cosmetic: an empty ``caller_user_id`` is
        fail-closed in the domain, so dropping the field here would not fail —
        it would quietly hide every draft note from its own author.
        """
        app, pool = _make_app(detail=_ticket_values("7"))

        @app.middleware("http")
        async def _stamp(request, call_next):  # noqa: ANN001, ANN202
            request.state.user_id = "user-42"
            return await call_next(request)

        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/7")
        assert resp.status_code == 200
        assert pool.graph.get_ticket_detail.await_args.args[0].caller_user_id == "user-42"

    async def test_the_domains_arrays_pass_through_untouched(self) -> None:
        """The gateway no longer parses; it forwards what the domain decoded."""
        vals = _ticket_values("7")
        vals["journals"] = [{"author": "Alice", "notes": "reproduced"}]
        vals["attachments"] = [{"filename": "trace.log", "filesize": 20480}]
        app, _ = _make_app(detail=vals)
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/7")
        body = resp.json()
        assert body["journals"][0]["author"] == "Alice"
        assert body["attachments"][0]["filesize"] == 20480


@pytest.mark.asyncio
class TestAttachmentProxy:
    def _manifest(self, filename: str) -> dict[str, object]:
        return {
            "found": True,
            "provider": "redmine",
            "attachments": [
                {
                    "filename": filename,
                    "content_url": (
                        f"https://rm.example/attachments/download/1/{filename}"
                    ),
                },
            ],
        }

    async def test_streams_bytes_under_owner_key(self) -> None:
        app, pool = _make_app(attachments=self._manifest("img.png"))
        pool.state.list_project_ticket_sources = AsyncMock(
            return_value=MagicMock(
                sources=[MagicMock(provider="redmine", owner_id="owner-1")],
            ),
        )
        pool.ticketing.get_ticket_attachment = AsyncMock(
            return_value=MagicMock(
                found=True, data=b"PNGBYTES",
                content_type="image/png", filename="img.png",
            ),
        )
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/7/attachments/img.png")
        assert resp.status_code == 200
        assert resp.content == b"PNGBYTES"
        assert resp.headers["content-type"] == "image/png"
        # Fetched under the OWNER's key with the ticket's OWN content_url.
        call = pool.ticketing.get_ticket_attachment.await_args
        assert call is not None
        req = call.args[0]
        assert req.user_id == "owner-1"
        assert req.provider == "redmine"
        assert req.content_url == (
            "https://rm.example/attachments/download/1/img.png"
        )

    async def test_unknown_filename_404_without_reaching_source(self) -> None:
        app, pool = _make_app(attachments=self._manifest("other.png"))
        pool.ticketing.get_ticket_attachment = AsyncMock()
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/7/attachments/img.png")
        assert resp.status_code == 404
        # A filename not on the ticket is never forwarded to the source (SSRF-safe).
        pool.ticketing.get_ticket_attachment.assert_not_awaited()

    async def test_an_unknown_ticket_404s(self) -> None:
        app, pool = _make_app()  # manifest says found: False
        pool.ticketing.get_ticket_attachment = AsyncMock()
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/999/attachments/img.png")
        assert resp.status_code == 404
        pool.ticketing.get_ticket_attachment.assert_not_awaited()

    async def test_source_returns_not_found_404(self) -> None:
        app, pool = _make_app(attachments=self._manifest("img.png"))
        pool.state.list_project_ticket_sources = AsyncMock(
            return_value=MagicMock(
                sources=[MagicMock(provider="redmine", owner_id="owner-1")],
            ),
        )
        pool.ticketing.get_ticket_attachment = AsyncMock(
            return_value=MagicMock(found=False, data=b"", content_type="", filename=""),
        )
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/7/attachments/img.png")
        assert resp.status_code == 404
