"""Requirement coverage crosses the gateway whole, and a taken number is answered as a conflict
(KC-2.13, R-KR-45).

The graph double answers with what the REAL servicer builds from the REAL domain over a store that
answers the three reads — so a field the response model drops differs from the producer's own answer,
and no fixture here was typed to match the view.
"""
from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    GetRequirementCoverageRequest,
    GetRequirementCoverageResponse,
    RequirementCoverageRow,
    RequirementDuplicateNumber,
    RequirementEntryRef,
    RequirementTestRef,
    RequirementUnknownReference,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import knowledge as knowledge_route
from api_gateway.routes import requirements as route
from api_gateway.schemas.requirements import (
    RequirementCoverageReport,
    RequirementCoverageView,
    RequirementDuplicateView,
    RequirementEntryView,
    RequirementTestView,
    RequirementUnknownReferenceView,
)
from fastapi import FastAPI, Request
from graph_service.audit import NullAuditEmitter
from graph_service.domain.claim_line_text import REVISIONS_IN_THE_PROJECT_CYPHER
from graph_service.domain.entry_requirements import requirement_props
from graph_service.domain.requirement_coverage import ITEMS_CYPHER, REQUIREMENTS_CYPHER, TESTS_CYPHER
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

pytestmark = pytest.mark.requirement("R-KR-45")

PID = "11111111-1111-1111-1111-111111111111"
ROWS: dict[str, list[dict[str, Any]]] = {
    REQUIREMENTS_CYPHER: [
        {"fqn": f"{PID}::r1", "title": "R-KR-01 · tested", "tags": json.dumps(["requirement", "implemented"])},
        {"fqn": f"{PID}::r2", "title": "R-KR-02 · untested", "tags": json.dumps(["requirement", "implemented"])},
        {"fqn": f"{PID}::r3", "title": "R-KR-03 · lagging", "tags": json.dumps(["requirement", "not-implemented"])},
        {"fqn": f"{PID}::r3b", "title": "R-KR-03 · twice", "tags": json.dumps(["requirement", "not-implemented"])},
    ],
    # As the writer stores an item's numbers — through its own function — and `ITEMS_CYPHER` returns them.
    ITEMS_CYPHER: [
        {"fqn": f"{PID}::i1", "title": "KC-1 · item", "tags": json.dumps(["kc-item", "status-done"]),
         "named": requirement_props("- Требования: R-KR-01, R-KR-03.")["requirements_named"], "chars": None},
        {"fqn": f"{PID}::i2", "title": "KC-2 · item", "tags": json.dumps(["kc-item"]),
         "named": requirement_props("- Требования: R-KR-01.")["requirements_named"], "chars": None},
    ],
    TESTS_CYPHER: [{"files": [
        {"path": "tests/test_a.py", "refs": json.dumps([
            {"id": "R-KR-01", "test": "test_a", "line": 3},
            {"id": "R-KR-03", "test": "<module>", "line": 1},
            {"id": "R-KR-99", "test": "test_ghost", "line": 9},
        ])},
    ], "unread": 0}],
}
#: The second world: one file whose marks could not be read and two never read — "untested" is unknown.
PARTLY_READ: dict[str, list[dict[str, Any]]] = {
    **ROWS,
    TESTS_CYPHER: [{
        "files": [*ROWS[TESTS_CYPHER][0]["files"], {"path": "tests/test_broken.py", "refs": "{"}],
        "unread": 2,
    }],
}


class _Store:
    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        self.rows = rows

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        if cypher == REVISIONS_IN_THE_PROJECT_CYPHER:
            return []  # a project without revisions: the report reads its heads (BR-4.4e)
        return self.rows[cypher]


class _Graph:
    """graph-service as it answers: the real servicer over the real domain."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]] = ROWS) -> None:
        self._servicer = GraphServiceImpl(repository=_Store(rows), audit=NullAuditEmitter())  # type: ignore[arg-type]
        self.knowledge_answer: dict[str, Any] = {}
        # A refusal arrives as graph-service's status (`servicer._refuse`), never as a body.
        self.knowledge_refusal: GRPCError | None = None

    async def get_requirement_coverage(self, request: GetRequirementCoverageRequest) -> GetRequirementCoverageResponse:
        return await self._servicer.get_requirement_coverage(request)

    async def create_knowledge(self, request: Any) -> Any:  # noqa: ANN401
        if self.knowledge_refusal is not None:
            raise self.knowledge_refusal
        return SimpleNamespace(json_payload=json.dumps(self.knowledge_answer))

    async def update_knowledge(self, request: Any) -> Any:  # noqa: ANN401
        if self.knowledge_refusal is not None:
            raise self.knowledge_refusal
        return SimpleNamespace(json_payload=json.dumps(self.knowledge_answer))


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Graph]:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    yield _Graph()


def _app(graph: _Graph) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.graph = graph
    pool.state = AsyncMock()
    pool.state.get_project.return_value = SimpleNamespace(project=SimpleNamespace(
        id=PID, owner_id="someone-else", company_id="co-1",
    ))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "user-7"
        request.state.user_role = "member"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(route.router)
    app.include_router(knowledge_route.router)
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw")


def _fields(message: type) -> set[str]:
    return set(message.__dataclass_fields__)  # type: ignore[attr-defined]


def test_every_field_graph_service_sends_is_declared() -> None:
    """Read off the generated messages: a field added to the proto and not to the view fails here."""
    assert _fields(GetRequirementCoverageResponse) == set(RequirementCoverageReport.model_fields)
    assert _fields(RequirementCoverageRow) == set(RequirementCoverageView.model_fields)
    assert _fields(RequirementTestRef) == set(RequirementTestView.model_fields)
    assert _fields(RequirementEntryRef) == set(RequirementEntryView.model_fields)
    assert _fields(RequirementUnknownReference) == set(RequirementUnknownReferenceView.model_fields)
    assert _fields(RequirementDuplicateNumber) == set(RequirementDuplicateView.model_fields)


@pytest.mark.parametrize("world", ["every file read", "partly read"])
async def test_the_report_arrives_as_graph_service_decided_it(graph: _Graph, world: str) -> None:
    if world == "partly read":
        graph = _Graph(PARTLY_READ)  # the fixture has already granted the permission
    produced = await graph.get_requirement_coverage(GetRequirementCoverageRequest(project_id=PID))

    async with _client(_app(graph)) as client:
        response = await client.get(f"/api/v1/projects/{PID}/requirements/coverage")

    assert response.status_code == 200, response.text
    body = response.json()
    # The message is a dataclass: its fields, snake-cased as declared, are what the route must carry.
    assert body == dataclasses.asdict(produced)
    assert body["tested_but_not_implemented"] == ["R-KR-03"]
    assert body["no_open_item"] == ["R-KR-03"], "not built, and only a done item names it (KC-2.23)"
    assert body["items_without_status"] == [{"fqn": f"{PID}::i2", "title": "KC-2 · item", "status": "unstated"}]
    assert body["unknown_references"] == [{"id": "R-KR-99", "path": "tests/test_a.py", "test": "test_ghost", "line": 9}]
    if world == "every file read":
        assert body["untested"] == ["R-KR-02"] and body["untested_unknown"] == ""
    else:
        assert body["untested"] == [] and "2 files" in body["untested_unknown"]
        assert body["unreadable_files"] == ["tests/test_broken.py"]


@pytest.mark.parametrize("route_call", ["create", "update"])
async def test_a_taken_number_is_a_conflict_that_names_itself(graph: _Graph, route_call: str) -> None:
    graph.knowledge_refusal = GRPCError(
        Status.ALREADY_EXISTS,
        "R-KR-07 is already the number of «R-KR-07 · holds» (pid::k). Give this requirement a number no "
        "entry carries, or edit that entry instead.",
    )
    async with _client(_app(graph)) as client:
        if route_call == "create":
            response = await client.post(f"/api/v1/projects/{PID}/knowledge", json={
                "title": "R-KR-07 · another", "content": "x", "type": "decision", "tags": ["requirement"],
            })
        else:
            response = await client.put(f"/api/v1/projects/{PID}/knowledge/pid::k2", json={"tags": ["requirement"]})

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["error"] == "already_exists" and "R-KR-07 is already" in detail["message"]


async def test_a_stale_body_is_still_a_conflict_that_names_itself(graph: _Graph) -> None:
    graph.knowledge_refusal = GRPCError(Status.ABORTED, "the entry changed since it was read")
    async with _client(_app(graph)) as client:
        response = await client.put(f"/api/v1/projects/{PID}/knowledge/pid::k2", json={"content": "y"})

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"] == "aborted"
