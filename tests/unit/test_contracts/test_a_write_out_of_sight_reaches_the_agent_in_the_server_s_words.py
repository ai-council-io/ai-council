"""An edit refused for the writer's line reaches the agent in graph-service's own words (BR-1.2).

The refusal is built by the real domain sentence (`write_scope.refusal_for_unseen`) and raised
by the real servicer; the real gateway route renders it through the one status table; the real
MCP renderer hands it to the model. Only the graph's answer to "which of these does the writer's
line not see" is a double — the query itself is held on a real Neo4j by
`tests/integration/test_a_write_never_reaches_an_entry_its_line_cannot_see_neo4j.py`.

The middle hop is held too: the line the gateway read off the query string is the line the
servicer judged, ``task_id`` included.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, UpdateKnowledgeRequest
from fastapi import FastAPI, Request
from graph_service.domain import visibility
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from httpx import ASGITransport, AsyncClient
from mcp_server.tools import knowledge_tool as kt

PID = "p1"
FQN = f"{PID}::knowledge/note/an-entry"
USER = "u-1"


async def _servicer_refusal(request: UpdateKnowledgeRequest) -> GRPCError:
    """What the real servicer raises for this request when the graph says the line does not see it."""
    from graph_service.servicer import GraphServiceImpl

    async def _unseen(*_a: object, **_k: object) -> list[visibility.UnseenEntry]:
        return [visibility.UnseenEntry(fqn=FQN, branches=("feat-a",))]

    async def _known(*_a: object, **_k: object) -> list[str]:
        return ["feat-b-fqn"]

    with (
        patch("graph_service.writer_line.settings") as lever,
        patch.object(visibility, "unseen_by_writer", _unseen),
        patch.object(visibility, "visible_branches", _known),
    ):
        lever.branch_scoped_reads = True
        with pytest.raises(GRPCError) as refused:
            await GraphServiceImpl(repository=object()).update_knowledge(request)  # type: ignore[arg-type]
    return refused.value


def _gateway(seen: list[UpdateKnowledgeRequest]) -> FastAPI:
    from api_gateway.routes import knowledge as routes

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        return await call_next(request)

    async def _update(request: UpdateKnowledgeRequest, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        seen.append(request)
        raise await _servicer_refusal(request)

    class _Graph:
        update_knowledge = staticmethod(_update)

    class _Pool:
        graph = _Graph()

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app


@pytest.mark.asyncio
async def test_the_refusal_travels_from_the_servicer_to_the_model_intact() -> None:
    seen: list[UpdateKnowledgeRequest] = []
    async with AsyncClient(transport=ASGITransport(app=_gateway(seen)), base_url="http://t") as client:
        response = await client.put(
            f"/api/v1/projects/{PID}/knowledge/{FQN}",
            params={"branch": "feat-b", "repo_id": "r1", "task_id": "task-9"},
            content=json.dumps({"content": "rewritten"}),
            headers={"content-type": "application/json"},
        )

    assert [(r.branch, r.repo_id, r.task_id) for r in seen] == [("feat-b", "r1", "task-9")]
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "failed_precondition"
    assert "'feat-a'" in detail["message"] and "'feat-b'" in detail["message"]
    assert "move_to_current_branch" in detail["message"]

    rendered = kt._rejection_report(httpx.HTTPStatusError(  # noqa: SLF001
        "refused", request=response.request, response=response,
    ))

    assert rendered is not None, "the MCP tool would raise httpx's sentence instead of the server's"
    assert 'kind="failed_precondition"' in rendered
    assert "does not see" in rendered
    assert "Nothing was written." in rendered


@pytest.mark.asyncio
async def test_the_servicer_refuses_before_it_reads_or_writes_anything() -> None:
    """The repository is a bare object: any read or write before the refusal would raise instead."""
    refused = await _servicer_refusal(UpdateKnowledgeRequest(
        project_id=PID, fqn=FQN, content="x", branch="feat-b", repo_id="r1",
    ))

    assert refused.status is Status.FAILED_PRECONDITION
    assert FQN in str(refused.message)


@pytest.mark.asyncio
async def test_the_refusal_names_the_way_out_on_each_road_that_writes() -> None:
    """Two kinds of writer reach this refusal (BR-1.4): an agent, whose line is its working tree, and
    a person on the Knowledge page, whose line is the branch picked there. Each must read its own
    way out — a person told only to "work from a tree" has nothing to act on."""
    refused = await _servicer_refusal(UpdateKnowledgeRequest(
        project_id=PID, fqn=FQN, content="x", branch="feat-b",
    ))

    message = str(refused.message)
    assert "tree" in message
    assert "branch picker" in message and "Knowledge page" in message
    assert "move_to_current_branch" in message
