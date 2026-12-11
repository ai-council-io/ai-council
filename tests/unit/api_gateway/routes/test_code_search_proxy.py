"""Tests for the code-search route — verify it stays a thin proxy.

The walker lives in parser-service; this route only exists to:
1. resolve project_id -> path via state-service,
2. forward to parser-service.code_search,
3. translate the proto response into the REST schema.

These tests pin that contract so the route cannot regress back into
"do filesystem work in the gateway" — which is exactly what froze the
event loop on 2026-04-30.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.parser.v1 import (
    CodeSearchFileCap as ProtoFileCap,
)
from ai_council_proto.ai_council.parser.v1 import (
    CodeSearchMatch as ProtoMatch,
)
from ai_council_proto.ai_council.parser.v1 import (
    CodeSearchResponse as ProtoCodeSearchResponse,
)
from api_gateway.routes.code_search import router
from fastapi import FastAPI
from grpclib import GRPCError, Status
from httpx import ASGITransport, AsyncClient


def _make_pool(*, project_path: str, search_resp: ProtoCodeSearchResponse) -> MagicMock:
    state = MagicMock()
    state.get_project = AsyncMock(
        return_value=SimpleNamespace(project=SimpleNamespace(path=project_path)),
    )
    parser = MagicMock()
    parser.code_search = AsyncMock(return_value=search_resp)

    pool = MagicMock()
    pool.state = state
    pool.parser = parser
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return pool


def _make_app(pool: MagicMock) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = pool
    app.include_router(router)
    return app


@pytest.mark.asyncio
async def test_code_search_forwards_to_parser_and_maps_response() -> None:
    proto_resp = ProtoCodeSearchResponse(
        matches=[
            ProtoMatch(
                file_path="src/a.py",
                line_number=42,
                line_content="HIT",
                context=["41: prev", "43: next"],
            ),
        ],
        truncated=True,
        truncation_reason="limit",
    )
    pool = _make_pool(project_path="/projects/demo", search_resp=proto_resp)
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            "/api/v1/projects/abc/code-search",
            params={"q": "HIT", "glob": "*.py", "limit": 5, "context_lines": 1},
        )

    assert r.status_code == 200
    body = r.json()
    assert body["truncated"] is True
    # The REST schema must surface the proto truncation_reason 1:1 — without
    # it the caller cannot tell "raise --limit" from "search bailed out
    # because the project was too large".
    assert body["truncation_reason"] == "limit"
    assert body["total"] == 1
    assert body["query"] == "HIT"
    assert body["matches"][0]["file_path"] == "src/a.py"
    assert body["matches"][0]["line_number"] == 42
    assert body["matches"][0]["context"] == ["41: prev", "43: next"]

    pool.parser.code_search.assert_awaited_once()
    sent = pool.parser.code_search.await_args.args[0]
    assert sent.project_path == "/projects/demo"
    assert sent.pattern == "HIT"
    assert sent.glob == "*.py"
    assert sent.limit == 5
    assert sent.context_lines == 1


@pytest.mark.asyncio
async def test_code_search_forwards_match_mode_params_and_maps_caps() -> None:
    proto_resp = ProtoCodeSearchResponse(
        matches=[ProtoMatch(file_path="src/a.py", line_number=1, line_content="HIT")],
        capped_files=[
            ProtoFileCap(file_path="src/noisy.py", total_matches=37, shown_matches=10),
        ],
    )
    pool = _make_pool(project_path="/projects/demo", search_resp=proto_resp)
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            "/api/v1/projects/abc/code-search",
            params={
                "q": r"def \w+", "regex": "true", "case": "sensitive",
                "max_matches_per_file": 10,
            },
        )

    assert r.status_code == 200
    assert r.json()["capped_files"] == [
        {"file_path": "src/noisy.py", "total_matches": 37, "shown_matches": 10},
    ]

    sent = pool.parser.code_search.await_args.args[0]
    assert sent.regex is True
    assert sent.case_mode == "sensitive"
    assert sent.max_matches_per_file == 10


@pytest.mark.asyncio
async def test_code_search_maps_invalid_argument_to_400() -> None:
    pool = _make_pool(
        project_path="/projects/demo",
        search_resp=ProtoCodeSearchResponse(),
    )
    pool.parser.code_search = AsyncMock(
        side_effect=GRPCError(
            Status.INVALID_ARGUMENT, "invalid regex: missing ), unterminated subpattern",
        ),
    )
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            "/api/v1/projects/abc/code-search",
            params={"q": "(unclosed", "regex": "true"},
        )

    assert r.status_code == 400
    detail = r.json()["detail"]
    assert detail["error"] == "bad_request"
    assert "invalid regex" in detail["message"]


@pytest.mark.asyncio
async def test_code_search_rejects_unknown_case_mode() -> None:
    pool = _make_pool(
        project_path="/projects/demo",
        search_resp=ProtoCodeSearchResponse(),
    )
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(
            "/api/v1/projects/abc/code-search",
            params={"q": "HIT", "case": "bogus"},
        )

    assert r.status_code == 422
    pool.parser.code_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_code_search_returns_404_when_project_missing() -> None:
    pool = MagicMock()
    pool.state = MagicMock()
    pool.state.get_project = AsyncMock(side_effect=RuntimeError("no such project"))
    pool.parser = MagicMock()
    pool.parser.code_search = AsyncMock()
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/projects/missing/code-search", params={"q": "HIT"})

    assert r.status_code == 404
    pool.parser.code_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_code_search_propagates_parser_unavailable() -> None:
    pool = _make_pool(
        project_path="/projects/demo",
        search_resp=ProtoCodeSearchResponse(),
    )
    pool.parser.code_search = AsyncMock(side_effect=RuntimeError("circuit open"))
    app = _make_app(pool)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/projects/abc/code-search", params={"q": "HIT"})

    assert r.status_code == 503
    assert "circuit open" in r.json()["detail"]
