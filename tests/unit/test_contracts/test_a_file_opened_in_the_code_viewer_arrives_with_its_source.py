"""A file opened on the Code screen arrives with its source: graph-service's answer, read by the gateway.

Measured 2026-11-19 on the stand: every file opened in the Code viewer showed no source, while
functions and classes did. graph-service told the gateway where a file starts (``start_line`` 1)
only on the branch that took the file's path from its FQN — the branch for a node whose projection
named no path. `declared_in` (ADR-197 amendment, `knowledge/note/bd3dc00b2d1341dd9682f7944cf24f83`)
made the projection name a `:File`'s own path, so that branch stopped running for every analysed
file, the entity arrived with ``start_line: null``, and the gateway, which reads a snippet only from a
known start, asked parser-service for nothing. The gateway's own test was green throughout: its
graph payload was written by hand and carried ``start_line: 1`` for a file.

So the gateway here is handed what the REAL producer answers, not a payload written for it. The row
the fake repository returns is derived from the projection (every alias it asks for), carrying what
a `:File` holds on the stand: its own path through `declared_in`, and no ``start_line`` — measured
2026-11-19, 0 of 604 049 `:File` nodes carry one, and 3 012 carry no path (branch-overlay stubs).
That the projection really answers a `:File`'s path is held on a real Neo4j by
``tests/integration/test_a_caller_held_by_its_language_file_names_its_path_neo4j.py``.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetResponse
from api_gateway.routes.entity_context import router
from fastapi import FastAPI, Request
from graph_service.domain.entity import ENTITY_PROPS_CYPHER, get_entity_context
from httpx import ASGITransport, AsyncClient

_PID = "a1000000-0000-4000-8000-000000000001"
_PATH = "ai-council/council-hooks/platforms.txt"
_FILE = f"{_PID}::file/{_PATH}"
_FUNCTION = f"{_PID}::python_function/ai-council.tool.run"
_SOURCE = "x86_64-unknown-linux-gnu\naarch64-apple-darwin\n"


def _projected(cypher: str) -> list[str]:
    """The aliases a query's final RETURN projects."""
    tail = cypher[cypher.rindex("RETURN"):]
    return re.findall(r"\bAS\s+`?(\w+)`?", tail)


def _row(fqn: str, node_type: str, **values: str | None) -> dict[str, Any]:
    row: dict[str, Any] = dict.fromkeys(_projected(ENTITY_PROPS_CYPHER))
    row.update(fqn=fqn, name=fqn.rsplit("/", 1)[-1], node_type=node_type, **values)
    return row


def _repository(row: dict[str, Any]) -> AsyncMock:
    async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == ENTITY_PROPS_CYPHER:
            return [row]
        if "RETURN n.fqn AS fqn" in cypher and params.get("fqn") == row["fqn"]:
            return [{"fqn": row["fqn"]}]
        return []

    repo = AsyncMock()
    repo.query = AsyncMock(side_effect=query)
    return repo


def _gateway(payload: str) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.graph.get_entity_context = AsyncMock(return_value=SimpleNamespace(json_payload=payload))
    pool.state.get_project = AsyncMock(
        return_value=SimpleNamespace(project=SimpleNamespace(path="/projects/ai_council")),
    )
    pool.parser.read_source_snippet = AsyncMock(
        return_value=ReadSourceSnippetResponse(content=_SOURCE, lines_returned=2, total_lines=2),
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _open_on_the_code_screen(row: dict[str, Any]) -> tuple[dict[str, Any], MagicMock]:
    """The producer answers the row; the gateway reads what it answered, as the UI asks it to."""
    produced = await get_entity_context(_repository(row), _PID, row["fqn"])
    app, pool = _gateway(json.dumps(produced))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.get(f"/api/v1/projects/{_PID}/entity-context/{row['fqn']}")
    assert response.status_code == 200, response.text
    return response.json(), pool


def test_the_row_carries_every_alias_the_producer_asks_for() -> None:
    # The control: a projection the parser of this file cannot read would leave the row empty, and
    # every case below would then be about a row the store never returns.
    aliases = _projected(ENTITY_PROPS_CYPHER)
    assert {"fqn", "node_type", "start_line", "end_line", "file_path"} <= set(aliases), aliases


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path_in_projection",
    [
        pytest.param(_PATH, id="an-analysed-file-names-its-own-path"),
        pytest.param(None, id="an-overlay-stub-takes-its-path-from-the-fqn"),
    ],
)
async def test_a_file_arrives_whole_from_its_first_line(path_in_projection: str | None) -> None:
    body, pool = await _open_on_the_code_screen(
        _row(_FILE, "File", loc="2", file_path=path_in_projection),
    )

    assert body["entity"]["start_line"] == 1, "a file begins at its first line, whatever its node holds"
    assert body["source_snippet"] == _SOURCE, "the Code screen shows nothing when this is empty"
    asked = pool.parser.read_source_snippet.call_args.args[0]
    assert (asked.file_path, asked.start_line, asked.loc, asked.max_lines) == (_PATH, 1, 0, 0)


@pytest.mark.asyncio
async def test_the_defect_of_2026_11_19_now_reaches_the_screen_as_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # graph-service as it was that day: a file arrives with its path and no start line. Then the
    # screen showed nothing at all; now it says what is missing.
    monkeypatch.setattr("graph_service.domain.entity._place_a_file", lambda entity, fqn: None)

    body, pool = await _open_on_the_code_screen(_row(_FILE, "File", loc="2", file_path=_PATH))

    assert body["source_snippet"] is None
    assert "start line" in str(body["source_unavailable_reason"]), body["source_unavailable_reason"]
    pool.parser.read_source_snippet.assert_not_called()


@pytest.mark.asyncio
async def test_a_function_arrives_as_its_own_lines() -> None:
    # The other road, and the control for the harness: a body is read from the lines its node holds.
    body, pool = await _open_on_the_code_screen(
        _row(_FUNCTION, "Function", start_line="7", end_line="15", file_path="ai-council/tool.py"),
    )

    assert body["source_snippet"] == _SOURCE
    asked = pool.parser.read_source_snippet.call_args.args[0]
    assert (asked.file_path, asked.start_line, asked.loc) == ("ai-council/tool.py", 7, 9)
