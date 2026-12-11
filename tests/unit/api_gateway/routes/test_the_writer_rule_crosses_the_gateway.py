"""HK-D25's writer rule crosses the gateway whole: every field mcp-server puts on a create reaches graph-service.

The expectation is read off the PRODUCER — mcp-server's `placement_fields` for the case that sets them all — not
listed here: a field added there and dropped by the gateway's model (pydantic drops undeclared keys silently) or by
the route that builds the proto request fails this test by name.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from api_gateway.routes.knowledge import router as knowledge_router
from fastapi import FastAPI, Request
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.unmeasured_write import placement_fields

from tests.unit.api_gateway.authz_stubs import stub_permissions

_PROJECT = "11111111-1111-1111-1111-111111111111"


class _Graph:
    def __init__(self) -> None:
        self.sent: dict[str, Any] = {}

    def __getattr__(self, rpc: str) -> Any:  # noqa: ANN401
        async def _call(request: Any) -> DomainJsonResponse:  # noqa: ANN401
            self.sent[rpc] = request
            return DomainJsonResponse(json_payload=json.dumps({"fqn": "knowledge/note/x", "content": "c"}))
        return _call


def _app(graph: _Graph, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    app = FastAPI()
    pool = MagicMock()
    pool.graph = graph
    pool.rag = AsyncMock()
    pool.state.get_project = AsyncMock(return_value=MagicMock(
        project=MagicMock(id=_PROJECT, owner_id="o", company_id="co-1"),
    ))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(knowledge_router)
    return app


#: The case in which the writer rule sets every field it has: nothing measured, and the writer codes elsewhere.
_PRODUCED = placement_fields(AnchorResolution(anchors=[], branch_unknown=True, coding_lines=("feat/x", "feat/y")))
#: The hold between lines (HK-D25, third amendment): what the session read pulls the entry to two unrelated branches.
_BETWEEN = placement_fields(AnchorResolution(anchors=[], branch_unknown=True, origin_lines=("feat/x", "feat/y")))


def test_the_producer_sets_fields_at_all() -> None:
    """Positive control: an empty producer would make the hop test below pass over nothing."""
    assert {"line_unmeasured", "held_reason", "hold_only_if_bound", "held_author_lines"} <= set(_PRODUCED)
    assert {"line_unmeasured", "held_reason", "held_lines"} <= set(_BETWEEN)


@pytest.mark.asyncio
@pytest.mark.parametrize("produced", [_PRODUCED, _BETWEEN], ids=["conditional-hold", "hold-between-lines"])
async def test_every_field_the_writer_rule_sets_reaches_graph_service(
    produced: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()
    body = {"type": "note", "title": "t", "content": "c", "upsert_by_title": True, **produced}
    transport = httpx.ASGITransport(app=_app(graph, monkeypatch))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(f"/api/v1/projects/{_PROJECT}/knowledge", json=body)

    assert response.status_code == 201, response.text
    sent = graph.sent["create_knowledge"]
    for key, value in produced.items():
        assert getattr(sent, key) == value, f"{key} did not reach graph-service as mcp-server set it"


@pytest.mark.asyncio
async def test_a_create_without_them_sends_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the Knowledge page and REST callers send nothing, and nothing is invented on the way."""
    graph = _Graph()
    transport = httpx.ASGITransport(app=_app(graph, monkeypatch))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        await client.post(f"/api/v1/projects/{_PROJECT}/knowledge", json={"type": "note", "title": "t", "content": "c"})

    sent = graph.sent["create_knowledge"]
    sent_rule = (sent.line_unmeasured, sent.held_reason, sent.hold_only_if_bound)
    assert sent_rule == ("", "", False)
    assert (sent.held_lines, sent.held_author_lines) == ([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", ["feat/y", ""], ids=["a-choice", "an-ordinary-move"])
async def test_the_chosen_line_reaches_graph_service_as_sent(chosen: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """mcp-server's choice of a line for a held entry is a field of the move: the gateway passes it, never decides."""
    graph = _Graph()
    body = {"anchors": [{"repo_id": "r", "branch": "feat/y", "commit_sha": ""}], "chosen_line": chosen}
    transport = httpx.ASGITransport(app=_app(graph, monkeypatch))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(f"/api/v1/projects/{_PROJECT}/knowledge/knowledge/note/x/move", json=body)

    assert response.status_code == 200, response.text
    assert graph.sent["move_knowledge"].chosen_line == chosen
