"""The source snippet the code viewer receives must be the whole entity.

``snippet_lines`` used to default to 50 on this route, so the Code Browser
showed the first 50 lines of every file and stopped — mid-function, with
nothing on screen admitting a cut had happened. The default is now "no cap
of my own": the entity's own extent bounds the read, and callers that DO
budget tokens (MCP) keep passing their cap explicitly.

These tests pin both directions plus the truncation report, because the
failure mode is silent by nature — a truncated file looks like a short file.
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
from httpx import ASGITransport, AsyncClient

FQN = "p1::file/ai-council/services/foo/bar.py"


def _graph_payload(node_type: str, props: dict[str, Any]) -> str:
    return json.dumps({
        "entity": {
            "fqn": FQN,
            "name": "bar.py",
            "node_type": node_type,
            "properties": props,
            "file_path": "ai-council/services/foo/bar.py",
            "start_line": 1,
            "end_line": None,
        },
        "breadcrumb": [],
        "dependencies": [],
        "dependents": [],
        "children": [],
        "smells": [],
        "patterns": [],
        "conventions": [],
        "knowledge": [],
        "arch_group": None,
        "file_path": "ai-council/services/foo/bar.py",
    })


def _make_app(
    *,
    payload: str,
    snippet: ReadSourceSnippetResponse,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.graph.get_entity_context = AsyncMock(
        return_value=SimpleNamespace(json_payload=payload),
    )
    pool.state.get_project = AsyncMock(
        return_value=SimpleNamespace(project=SimpleNamespace(path="/clones/p1")),
    )
    pool.parser.read_source_snippet = AsyncMock(return_value=snippet)
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_no_snippet_lines_asks_parser_for_the_whole_file() -> None:
    app, pool = _make_app(
        payload=_graph_payload("File", {"loc": 182}),
        snippet=ReadSourceSnippetResponse(
            content="\n".join(f"line{i}" for i in range(1, 183)),
            lines_returned=182,
            total_lines=182,
        ),
    )
    async with _client(app) as client:
        resp = await client.get(f"/api/v1/projects/p1/entity-context/{FQN}")

    assert resp.status_code == 200
    req = pool.parser.read_source_snippet.call_args.args[0]
    # No cap of the gateway's own — and a File's extent is the file, not the
    # ``loc`` metric that was written at analysis time.
    assert req.max_lines == 0
    assert req.loc == 0

    body = resp.json()
    assert body["source_snippet"].splitlines()[-1] == "line182"
    assert body["source_total_lines"] == 182
    assert body["source_truncated"] is False


@pytest.mark.asyncio
async def test_explicit_snippet_lines_is_forwarded_as_the_cap() -> None:
    app, pool = _make_app(
        payload=_graph_payload("Class", {"loc": 235}),
        snippet=ReadSourceSnippetResponse(
            content="\n".join(f"line{i}" for i in range(1, 11)),
            lines_returned=10,
            total_lines=235,
        ),
    )
    async with _client(app) as client:
        resp = await client.get(
            f"/api/v1/projects/p1/entity-context/{FQN}",
            params={"snippet_lines": 10},
        )

    assert resp.status_code == 200
    req = pool.parser.read_source_snippet.call_args.args[0]
    assert req.max_lines == 10
    assert req.loc == 235

    body = resp.json()
    assert body["source_total_lines"] == 235
    assert body["source_truncated"] is True


@pytest.mark.asyncio
async def test_an_empty_file_leaves_the_counters_at_zero() -> None:
    # An empty answer is an empty file: parser-service refuses with a status when it cannot read
    # one (test_entity_context_says_why_there_is_no_source.py).
    app, _pool = _make_app(
        payload=_graph_payload("File", {"loc": 12}),
        snippet=ReadSourceSnippetResponse(content="", lines_returned=0, total_lines=0),
    )
    async with _client(app) as client:
        resp = await client.get(f"/api/v1/projects/p1/entity-context/{FQN}")

    body = resp.json()
    assert body["source_snippet"] == ""
    assert body["source_total_lines"] == 0
    assert body["source_truncated"] is False
    assert body["source_unavailable_reason"] is None
