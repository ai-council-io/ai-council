"""What graph-service answers for a tree level or a path reaches the browser whole (ADR-161).

`response_model` is a filter: a key the producer returns and the schema does not declare is dropped
between the services with nothing failing (convention
`a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader`). So the expectation is
COMPUTED, not listed: the real graph-service domain functions run against a store faked at its
query seam, over every state whose answer has a different shape — the roots, a middle page (a
`next_offset` to follow), a last page (`next_offset` null), a leaf (no nodes), a path, and a path to
something the tree does not draw (no steps) — and the route must hand each one to the client
unchanged. Round-tripping the VALUE, not only comparing key sets, is deliberate: a schema can
declare a key and still send it empty (`knowledge/decision/6b26d93655c64f02a20e302f0b29bd58`).

The same routes also carry the reader's page to graph-service and each refusal back as its own
status: a page outside the bounds is 400, a parent the tree does not hold is 404.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.tree import router
from fastapi import FastAPI, Request
from graph_service.domain import tree
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import GRPCError
from httpx import ASGITransport, AsyncClient

PID = "0f4b5c0e-9d7a-4c1e-8f3b-2a6d9e1c7b55"
ROOT = f"{PID}::directory/."
SRC = f"{PID}::directory/src"
APP = f"{PID}::file/src/app.py"
MAIN_DIR = f"{PID}::directory/src/main"
JAVA_DIR = f"{PID}::directory/src/main/java"


class _Store:
    """The graph store as the domain sees it: each query text answers the rows given for it."""

    def __init__(self, answers: dict[str, list[dict[str, Any]]]) -> None:
        self._answers = answers

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return self._answers.get(cypher, [])


def _node(fqn: str, name: str, node_type: str, child_count: int) -> dict[str, Any]:
    return {"fqn": fqn, "name": name, "node_type": node_type, "child_count": child_count}


_LEVELS: tuple[tuple[str, dict[str, Any], dict[str, list[dict[str, Any]]]], ...] = (
    ("the roots", {}, {
        tree.TREE_ROOTS_TOTAL_CYPHER: [{"total": 1}],
        tree.TREE_ROOTS_PAGE_CYPHER: [_node(ROOT, ".", "Directory", 2)],
    }),
    ("a middle page", {"parent_fqn": SRC, "offset": 0, "limit": 1}, {
        tree.TREE_CHILDREN_TOTAL_CYPHER: [{"total": 2}],
        tree.TREE_CHILDREN_PAGE_CYPHER: [_node(APP, "app.py", "File", 3)],
    }),
    ("a last page", {"parent_fqn": SRC, "offset": 1, "limit": 1}, {
        tree.TREE_CHILDREN_TOTAL_CYPHER: [{"total": 2}],
        tree.TREE_CHILDREN_PAGE_CYPHER: [_node(f"{PID}::file/src/b.py", "b.py", "File", 0)],
    }),
    ("a leaf", {"parent_fqn": APP}, {tree.TREE_CHILDREN_TOTAL_CYPHER: [{"total": 0}]}),
    ("a folded row", {"parent_fqn": SRC}, {
        tree.TREE_CHILDREN_TOTAL_CYPHER: [{"total": 1}],
        tree.TREE_CHILDREN_PAGE_CYPHER: [_node(MAIN_DIR, "main", "Directory", 1)],
        tree.TREE_FOLD_CYPHER: [{"fqn": MAIN_DIR, "child_fqn": JAVA_DIR, "name": "java", "child_count": 4}],
    }),
)

_PATHS: tuple[tuple[str, str, dict[str, list[dict[str, Any]]]], ...] = (
    ("a path", APP, {
        tree.TREE_CHAIN_CYPHER: [{"chain": [ROOT, SRC, APP]}],
        tree.TREE_ROOT_INDEX_CYPHER: [{"index": 0}],
        tree.TREE_STEP_INDEX_CYPHER: [{"fqn": SRC, "index": 0}, {"fqn": APP, "index": 1}],
    }),
    ("a path to something the tree does not draw", f"{PID}::table/users", {}),
)


async def _produced_level(kwargs: dict[str, Any], answers: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    return await tree.get_tree_level(_Store(answers), PID, **kwargs)  # type: ignore[arg-type]


def _make_app(pool: MagicMock) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    app.include_router(router)
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.parametrize(("state", "kwargs", "answers"), _LEVELS, ids=[s for s, _, _ in _LEVELS])
async def test_every_level_the_producer_answers_reaches_the_client_unchanged(
    state: str, kwargs: dict[str, Any], answers: dict[str, list[dict[str, Any]]],
) -> None:
    produced = await _produced_level(kwargs, answers)
    pool = MagicMock()
    pool.graph.get_tree = AsyncMock(return_value=DomainJsonResponse(json_payload=json.dumps(produced)))
    params = {k: v for k, v in (("parent", kwargs.get("parent_fqn")), ("offset", kwargs.get("offset")),
                                ("limit", kwargs.get("limit"))) if v is not None}

    async with _client(_make_app(pool)) as client:
        resp = await client.get(f"/api/v1/projects/{PID}/tree", params=params)

    assert resp.status_code == 200, resp.text
    assert resp.json() == produced, f"{state}: the gateway changed what graph-service answered"
    call = pool.graph.get_tree.await_args
    assert call is not None, "the route never asked graph-service"
    sent = call.args[0]
    assert (sent.project_id, sent.parent_fqn, sent.offset, sent.limit) == (
        PID, kwargs.get("parent_fqn", ""), kwargs.get("offset", 0), kwargs.get("limit", 0),
    ), "the reader's page reaches graph-service as asked; an omitted limit is 0, the server's default"


@pytest.mark.parametrize(("state", "fqn", "answers"), _PATHS, ids=[s for s, _, _ in _PATHS])
async def test_every_path_the_producer_answers_reaches_the_client_unchanged(
    state: str, fqn: str, answers: dict[str, list[dict[str, Any]]],
) -> None:
    produced = await tree.get_tree_path(_Store(answers), PID, fqn)  # type: ignore[arg-type]
    pool = MagicMock()
    pool.graph.get_tree_path = AsyncMock(return_value=DomainJsonResponse(json_payload=json.dumps(produced)))

    async with _client(_make_app(pool)) as client:
        resp = await client.get(f"/api/v1/projects/{PID}/tree/path", params={"fqn": fqn})

    assert resp.status_code == 200, resp.text
    assert resp.json() == produced, f"{state}: the gateway changed what graph-service answered"
    call = pool.graph.get_tree_path.await_args
    assert call is not None, "the route never asked graph-service"
    sent = call.args[0]
    assert (sent.project_id, sent.fqn) == (PID, fqn)


def test_the_scenarios_exercise_every_shape() -> None:
    """A scenario list that never produced a `next_offset` would pass the round trip blind."""
    import asyncio

    produced = [asyncio.run(_produced_level(kwargs, answers)) for _, kwargs, answers in _LEVELS]
    assert any(p["next_offset"] is not None for p in produced), "no middle page among the scenarios"
    assert any(p["next_offset"] is None and p["nodes"] for p in produced), "no last page"
    assert any(not p["nodes"] for p in produced), "no empty level"
    assert any(n["folded"] for p in produced for n in p["nodes"]), "no folded row"
    paths = [asyncio.run(tree.get_tree_path(_Store(a), PID, f)) for _, f, a in _PATHS]  # type: ignore[arg-type]
    assert any(p["steps"] for p in paths) and any(not p["steps"] for p in paths)


@pytest.mark.parametrize(("status", "expected"), [
    (GRPCStatus.INVALID_ARGUMENT, 400),
    (GRPCStatus.NOT_FOUND, 404),
])
async def test_a_refusal_reaches_the_reader_as_itself(status: GRPCStatus, expected: int) -> None:
    pool = MagicMock()
    pool.graph.get_tree = AsyncMock(side_effect=GRPCError(status, "said by graph-service"))

    async with _client(_make_app(pool)) as client:
        resp = await client.get(f"/api/v1/projects/{PID}/tree", params={"parent": APP, "limit": 5000})

    assert resp.status_code == expected
    assert "said by graph-service" in resp.text, "the server's own sentence is the detail"
