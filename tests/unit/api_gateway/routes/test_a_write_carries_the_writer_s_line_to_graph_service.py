"""Every knowledge write by an existing entry hands graph-service the writer's line (BR-1.1).

The gateway decides nothing by it: it reads ``branch``, ``repo_id`` and ``base`` — what a read takes —
and puts them on the request it builds. Each test runs the real router behind the real edit gate
against a graph double that records what it was sent. A caller that sent no line (the Knowledge
page today, BR-1.4) reaches graph-service with an empty one, never a guessed branch.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from api_gateway.routes.knowledge import router as knowledge_router
from fastapi import FastAPI, Request
from graph_service import knowledge_write_rpcs
from graph_service.domain.anchors import BranchAnchor

from tests.unit.api_gateway.authz_stubs import stub_permissions

_PROJECT = "11111111-1111-1111-1111-111111111111"
_REPO = "22222222-2222-2222-2222-222222222222"
_FQN = "knowledge/note/entry"
_BASE = f"/api/v1/projects/{_PROJECT}/knowledge"
_MERGE_BASE = "0123456789abcdef0123456789abcdef01234567"
_LINE = {"branch": "feat/x", "repo_id": _REPO, "base": _MERGE_BASE}


class _Graph:
    """Answers every RPC with a plain entry, and keeps what each was sent."""

    def __init__(self) -> None:
        self.sent: dict[str, Any] = {}

    def __getattr__(self, rpc: str) -> Any:  # noqa: ANN401
        async def _call(request: Any) -> DomainJsonResponse:  # noqa: ANN401
            self.sent[rpc] = request
            answer = {"fqn": _FQN, "title": "t", "type": "note", "content": "c",
                      "deleted": True, "restored": True}
            return DomainJsonResponse(json_payload=json.dumps(answer))
        return _call


def _app(graph: _Graph, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    # The routes under test are gated on knowledge:view / knowledge:edit; any other question is denied.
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


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        yield client


#: (the RPC, the HTTP call that reaches it): every gateway road of the population the gate derives.
_ROADS = [
    ("create_knowledge", "POST", _BASE, {"type": "note", "title": "t", "content": "c", "upsert_by_title": True}),
    ("update_knowledge", "PUT", f"{_BASE}/{_FQN}", {"title": "t"}),
    ("delete_knowledge", "DELETE", f"{_BASE}/{_FQN}", None),
    ("restore_knowledge", "POST", f"{_BASE}/{_FQN}/restore", None),
    ("declare_supersession", "POST", f"{_BASE}/{_FQN}/supersede",
     {"superseded_by_fqn": "knowledge/note/other", "reason": "the other says it better"}),
    ("merge_knowledge", "POST", f"{_BASE}/merge",
     {"target_fqn": _FQN, "source_fqns": ["knowledge/note/other"], "merged_content": "c"}),
    ("approve_knowledge", "POST", f"{_BASE}/{_FQN}/approve", None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rpc", "method", "url", "body"), _ROADS, ids=[r[0] for r in _ROADS])
async def test_the_writer_s_line_reaches_graph_service(
    monkeypatch: pytest.MonkeyPatch, rpc: str, method: str, url: str, body: dict[str, Any] | None,
) -> None:
    graph = _Graph()
    async with _client(_app(graph, monkeypatch)) as client:
        response = await client.request(method, url, params=_LINE, json=body)

    assert response.status_code < 300, response.text
    sent = graph.sent[rpc]
    assert (sent.branch, sent.repo_id, sent.base) == ("feat/x", _REPO, _MERGE_BASE)


@pytest.mark.asyncio
@pytest.mark.parametrize(("rpc", "method", "url", "body"), _ROADS, ids=[r[0] for r in _ROADS])
async def test_a_caller_without_a_line_reaches_graph_service_with_an_empty_one(
    monkeypatch: pytest.MonkeyPatch, rpc: str, method: str, url: str, body: dict[str, Any] | None,
) -> None:
    graph = _Graph()
    async with _client(_app(graph, monkeypatch)) as client:
        response = await client.request(method, url, json=body)

    assert response.status_code < 300, response.text
    sent = graph.sent[rpc]
    assert (sent.branch, sent.repo_id, sent.base) == ("", "", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", ["task-77", ""], ids=["task-stand", "ordinary-branch"])
async def test_create_binds_pending_anchors_to_the_writers_stand(
    monkeypatch: pytest.MonkeyPatch, task_id: str,
) -> None:
    graph = _Graph()
    async with _client(_app(graph, monkeypatch)) as client:
        response = await client.post(
            _BASE, params={**_LINE, "task_id": task_id},
            json={"title": "t", "content": "c", "anchors": [{"repo_id": _REPO, "branch": "feat/x"}]},
        )
    assert response.status_code == 201, response.text

    create = AsyncMock(return_value={"fqn": _FQN})
    monkeypatch.setattr(knowledge_write_rpcs.knowledge_entries, "create_knowledge", create)
    servicer = knowledge_write_rpcs.KnowledgeWriteRpcs()
    monkeypatch.setattr(servicer, "_repo", AsyncMock(), raising=False)
    monkeypatch.setattr(servicer, "_validator", MagicMock(), raising=False)
    monkeypatch.setattr(servicer, "_audit", AsyncMock(), raising=False)
    monkeypatch.setattr(servicer, "_apoc_export", AsyncMock(), raising=False)
    await servicer.create_knowledge(graph.sent["create_knowledge"])

    assert create.await_args is not None
    assert create.await_args.kwargs["anchors"] == [BranchAnchor(_REPO, "feat/x", task_id=task_id)]
