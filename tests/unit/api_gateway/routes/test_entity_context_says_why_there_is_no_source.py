"""When the Code screen cannot show an entity's source, the answer says why — through the real route.

Until 2026-11-19 every such case answered ``source_snippet: null`` and nothing else, the same as an
entity with no source at all, and the screen simply drew no "Source" card: a file missing from disk,
a parser-service that did not answer and the graph defect of that day (a file arriving with no start
line, `knowledge/note/5856b95a1f65499b983143f4b5a8c57d`) all looked like "nothing to show". The route
here carries its real ``response_model``, which would drop a field it does not declare.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetResponse
from api_gateway.routes.entity_context import router
from fastapi import FastAPI, Request
from grpclib import GRPCError, Status
from httpx import ASGITransport, AsyncClient

_PID = "p1"
_FQN = f"{_PID}::file/ai-council/pkg/gone.py"


def _payload(node_type: str, *, file_path: str | None, start_line: int | None) -> str:
    return json.dumps({
        "entity": {"fqn": _FQN, "name": "gone.py", "node_type": node_type, "properties": {},
                   "file_path": file_path, "start_line": start_line, "end_line": None},
        "breadcrumb": [], "dependencies": [], "dependents": [], "children": [], "smells": [],
        "patterns": [], "conventions": [], "knowledge": [], "arch_group": None,
        "file_path": file_path, "start_line": start_line,
    })


def _gateway(payload: str, *, snippet: Any = None, project: Any = None) -> tuple[FastAPI, MagicMock]:  # noqa: ANN401
    app = FastAPI()
    pool = MagicMock()
    pool.graph.get_entity_context = AsyncMock(return_value=SimpleNamespace(json_payload=payload))
    pool.state.get_project = (
        project if project is not None
        else AsyncMock(return_value=SimpleNamespace(project=SimpleNamespace(path="/projects/ai_council")))
    )
    pool.parser.read_source_snippet = (
        snippet if snippet is not None
        else AsyncMock(return_value=ReadSourceSnippetResponse(content="x = 1", lines_returned=1, total_lines=1))
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _open(app: FastAPI) -> dict[str, Any]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.get(f"/api/v1/projects/{_PID}/entity-context/{_FQN}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_a_file_gone_from_disk_carries_the_parser_s_sentence() -> None:
    sentence = "pkg/gone.py is not on disk in /projects/ai_council — it was moved or deleted"
    app, _ = _gateway(
        _payload("File", file_path="ai-council/pkg/gone.py", start_line=1),
        snippet=AsyncMock(side_effect=GRPCError(Status.NOT_FOUND, sentence)),
    )

    body = await _open(app)

    assert body["source_snippet"] is None
    assert body["source_unavailable_reason"] == sentence


@pytest.mark.asyncio
async def test_a_parser_that_did_not_answer_is_named() -> None:
    app, _ = _gateway(
        _payload("File", file_path="ai-council/pkg/gone.py", start_line=1),
        snippet=AsyncMock(side_effect=OSError("Connection refused")),
    )

    body = await _open(app)

    assert body["source_snippet"] is None
    assert "parser-service" in body["source_unavailable_reason"]
    assert "Connection refused" in body["source_unavailable_reason"]


@pytest.mark.asyncio
async def test_an_entity_with_a_file_and_no_start_line_says_so_and_reads_nothing() -> None:
    # The shape of the 2026-11-19 defect: the screen would have said this instead of nothing.
    app, pool = _gateway(_payload("File", file_path="ai-council/pkg/gone.py", start_line=None))

    body = await _open(app)

    assert body["source_snippet"] is None
    assert "start line" in body["source_unavailable_reason"]
    assert "ai-council/pkg/gone.py" in body["source_unavailable_reason"]
    pool.parser.read_source_snippet.assert_not_called()


@pytest.mark.asyncio
async def test_a_project_whose_location_could_not_be_read_says_so() -> None:
    app, pool = _gateway(
        _payload("File", file_path="ai-council/pkg/gone.py", start_line=1),
        project=AsyncMock(side_effect=GRPCError(Status.UNAVAILABLE, "state-service is restarting")),
    )

    body = await _open(app)

    assert body["source_snippet"] is None
    assert "state-service is restarting" in body["source_unavailable_reason"]
    pool.parser.read_source_snippet.assert_not_called()


@pytest.mark.asyncio
async def test_an_entity_in_no_file_has_nothing_to_show_and_no_failure() -> None:
    # The control: a directory has no source of its own, and that is not a reason to apologise.
    app, pool = _gateway(_payload("Directory", file_path=None, start_line=None))

    body = await _open(app)

    assert body["source_snippet"] is None
    assert body["source_unavailable_reason"] is None
    pool.parser.read_source_snippet.assert_not_called()


@pytest.mark.asyncio
async def test_an_empty_file_arrives_empty_not_missing() -> None:
    app, _ = _gateway(
        _payload("File", file_path="ai-council/pkg/empty.py", start_line=1),
        snippet=AsyncMock(return_value=ReadSourceSnippetResponse(content="", lines_returned=0, total_lines=0)),
    )

    body = await _open(app)

    assert body["source_snippet"] == ""
    assert body["source_total_lines"] == 0
    assert body["source_unavailable_reason"] is None
