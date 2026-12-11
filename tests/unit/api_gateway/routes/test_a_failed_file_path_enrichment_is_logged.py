"""A semantic search whose file-path enrichment fails still answers — and says why in the log.

WHAT THIS DOES NOT DO: it does not make the enrichment faster or bound its time; the gateway still
waits for graph-service as long as the transport allows. It checks only that the degradation is
visible where an operator reads it.

## Why it exists — measured on production, 2026-09-15

`ResolveEntityFiles` took 80 s per semantic search, and the route's catch-all around it logged at
`debug`: had the call failed instead of crawling, the answer would have gone out without file
paths and nothing in the gateway's log would have said so. The project's rule is that a path
degrading to a partial answer logs the cause at warning with the traceback, naming what it called.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import SearchResponse, SearchResult
from ai_council_shared.embedding_model import model_for
from ai_council_shared.vector_collections import CODE_ELEMENTS

_FQN = "p-1::python_class/a.C"


def _request(resolve: AsyncMock) -> Any:
    answer = SearchResponse(
        results=[SearchResult(fqn=Fqn(value=_FQN), text="class C", score=0.9)],
        model=model_for(CODE_ELEMENTS).name,
    )
    pool = SimpleNamespace(
        vector=SimpleNamespace(search=AsyncMock(return_value=answer)),
        graph=SimpleNamespace(resolve_entity_files=resolve),
    )
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(grpc_pool=pool)))


async def _search(request: Any) -> dict[str, Any]:
    from api_gateway.routes.search import CollectionFilter, semantic_search

    # Every defaulted parameter is passed: called directly, FastAPI resolves none of them.
    return await semantic_search(
        request, "p-1", q="class", collection=CollectionFilter.CODE_ELEMENTS, limit=10, label="",
    )


@pytest.mark.asyncio
async def test_a_failed_enrichment_answers_without_paths_and_logs_the_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    resolve = AsyncMock(side_effect=RuntimeError("graph-service deadline exceeded"))
    with caplog.at_level(logging.DEBUG, logger="api_gateway.routes.search"):
        out = await _search(_request(resolve))

    assert [r["fqn"] for r in out["results"]] == [_FQN]
    assert out["results"][0]["file_path"] is None
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings, "the enrichment failed and nothing at warning or above said so"
    assert "ResolveEntityFiles" in warnings[0].getMessage()
    assert warnings[0].exc_info is not None, "the cause must travel with the record"


@pytest.mark.asyncio
async def test_a_successful_enrichment_fills_the_path_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """CONTROL: without it, a route that warned on every search would pass the test above."""
    resolve = AsyncMock(return_value=SimpleNamespace(json_payload=json.dumps({"files": {_FQN: "a.py"}})))
    with caplog.at_level(logging.DEBUG, logger="api_gateway.routes.search"):
        out = await _search(_request(resolve))

    assert out["results"][0]["file_path"] == "a.py"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
