"""`POST /api/v1/query` and `POST /api/v1/find-similar` hand rag-service the line the caller stated (ADR-233, BR-4.5b).

The body carries `branch`, `repo`, `base` and `task_id` — the coordinates `brief-me-on` and `check-conventions`
already carry, plus the task stand the vector path reads — and the route forwards them as sent into
`QueryRequest` / `FindSimilarRequest`. A body that names none forwards none: graph-service decides what a question
without a line reads.

WHAT TURNS THESE RED: a schema without the fields (pydantic drops an undeclared key silently); a route that builds
the proto request without them.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.enforcement import router as enforcement_router
from api_gateway.routes.query import router as query_router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from .test_query import _attach_project

_BASE = "0123456789abcdef0123456789abcdef01234567"
_LINE = {"branch": "feat/x", "repo": "r1", "base": _BASE, "task_id": "t1"}


def _app(rag: MagicMock) -> FastAPI:
    pool = _attach_project(MagicMock())
    pool.rag = rag
    app = FastAPI()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_role = "admin"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(query_router)
    app.include_router(enforcement_router)
    return app


async def _post(app: FastAPI, url: str, body: dict[str, Any]) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(url, json=body)
    assert response.status_code == 200, response.text


def _rag() -> MagicMock:
    rag = MagicMock()
    rag.query = AsyncMock(return_value=MagicMock(answer="", sources=[], degraded=[]))
    rag.find_similar_implementations = AsyncMock(
        return_value=MagicMock(results=[], total_searched=0, matched_knowledge=[], degraded=[]),
    )
    return rag


def _line_of(sent: Any) -> tuple[str, str, str, str]:  # noqa: ANN401
    return (sent.branch, sent.repo_id, sent.base, sent.task_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "method", "body"), [
    ("/api/v1/query", "query", {"project_id": "p1", "question": "where is the ledger"}),
    ("/api/v1/find-similar", "find_similar_implementations", {"project_id": "p1", "description": "a ledger"}),
])
async def test_the_stated_line_reaches_rag(url: str, method: str, body: dict[str, Any]) -> None:
    rag = _rag()
    await _post(_app(rag), url, {**body, **_LINE})
    sent = getattr(rag, method).await_args.args[0]
    assert _line_of(sent) == ("feat/x", "r1", _BASE, "t1")


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "method", "body"), [
    ("/api/v1/query", "query", {"project_id": "p1", "question": "where is the ledger"}),
    ("/api/v1/find-similar", "find_similar_implementations", {"project_id": "p1", "description": "a ledger"}),
])
async def test_a_body_naming_no_line_forwards_none(url: str, method: str, body: dict[str, Any]) -> None:
    rag = _rag()
    await _post(_app(rag), url, body)
    assert _line_of(getattr(rag, method).await_args.args[0]) == ("", "", "", "")
