"""The marks of the entries a session was shown, through the gateway (KC-4.1).

graph-service decides which entries are marked and what the caller may see; the gateway is a thin
proxy. What a thin proxy gets wrong here: a field of the mark dropped by the response model (the
hook then names a mark without review's words), the earlier-text flag folded from "not judged" to
false, the order of the marks changed, the caller not forwarded (the visibility read then answers for
nobody), a refusal's sentence thrown away, the wrong grant.

The marks fed to the route are built by graph-service's OWN wire mapper (`_entry_mark`) from the
dataclass its domain returns, never typed as messages here.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    EntryMark as EntryMarkMessage,
)
from ai_council_proto.ai_council.graph.v1 import (
    EntryMarkRelation,
    ListEntryMarksRequest,
    ListEntryMarksResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import knowledge_review as route
from api_gateway.schemas.knowledge_review import EntryMarkRelationView, EntryMarksPage, EntryMarkView
from fastapi import FastAPI, Request
from graph_service.claim_review_rpcs import _entry_mark
from graph_service.domain.claim_delivery import EntryMark, MarkRelation
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

pytestmark = pytest.mark.requirement("R-KR-28")

PID = "11111111-1111-1111-1111-111111111111"
URL = f"/api/v1/projects/{PID}/knowledge-marks"
REPLACED = _entry_mark(EntryMark(
    entry_fqn=f"{PID}::knowledge/note/old", title="How f hashed", mark="superseded",
    replaced_by=(MarkRelation(fqn=f"{PID}::knowledge/note/new", title="How f hashes"),),
    declared_replaced_by=(MarkRelation(fqn=f"{PID}::knowledge/note/adr", title="ADR-9", reason="moved to ADR-9"),),
))
OUTDATED = _entry_mark(EntryMark(
    entry_fqn=f"{PID}::knowledge/note/cache", title="The cache", mark="outdated", commit="c9",
    divergence="the cache is keyed by tenant now", of_earlier_text=True,
))


class _Graph:
    def __init__(self) -> None:
        self.asked: list[ListEntryMarksRequest] = []
        self.answer: ListEntryMarksResponse | Exception = ListEntryMarksResponse(
            marks=[REPLACED, OUTDATED], visible=7,
        )

    async def list_entry_marks(self, request: ListEntryMarksRequest) -> ListEntryMarksResponse:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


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
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw")


def _fields(message: type) -> set[str]:
    return set(message.__dataclass_fields__)  # type: ignore[attr-defined]


def test_every_field_graph_service_sends_is_declared() -> None:
    """Read off the generated messages: a field added to the proto and not to the view fails here."""
    assert _fields(EntryMarkMessage) == set(EntryMarkView.model_fields)
    assert _fields(EntryMarkRelation) == set(EntryMarkRelationView.model_fields)
    assert _fields(ListEntryMarksResponse) == set(EntryMarksPage.model_fields)


@pytest.mark.asyncio
async def test_the_marks_arrive_whole_in_order_for_the_caller(graph: _Graph) -> None:
    body = {"branch": "feat/x", "repo_id": "r", "entry_fqns": [REPLACED.entry_fqn, OUTDATED.entry_fqn]}
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json=body)

    assert response.status_code == 200, response.text
    page = response.json()
    assert page["visible"] == 7
    assert [m["entry_fqn"] for m in page["marks"]] == [REPLACED.entry_fqn, OUTDATED.entry_fqn]
    replaced, outdated = page["marks"]
    assert replaced["of_earlier_text"] is None, "«not judged» must not arrive as «the same text»"
    assert replaced["replaced_by"] == [{"fqn": f"{PID}::knowledge/note/new", "title": "How f hashes", "reason": ""}]
    assert replaced["declared_replaced_by"] == [
        {"fqn": f"{PID}::knowledge/note/adr", "title": "ADR-9", "reason": "moved to ADR-9"},
    ]
    assert outdated["declared_replaced_by"] == []
    assert (outdated["mark"], outdated["commit"], outdated["of_earlier_text"]) == ("outdated", "c9", True)
    assert outdated["divergence"] == "the cache is keyed by tenant now"
    [asked] = graph.asked
    assert (asked.project_id, asked.branch, asked.repo_id, asked.caller_user_id) == (PID, "feat/x", "r", "user-7")
    assert asked.entry_fqns == body["entry_fqns"]


@pytest.mark.asyncio
async def test_a_refusal_carries_the_server_s_words(graph: _Graph) -> None:
    graph.answer = GRPCError(GRPCStatus.INVALID_ARGUMENT, "10001 entries named; at most 10000 per request")
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ["e"]})

    assert response.status_code == 400
    assert "at most 10000" in response.text


@pytest.mark.asyncio
async def test_reading_the_marks_needs_knowledge_view(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, grants=())
    graph = _Graph()
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ["e"]})

    assert response.status_code == 403
    assert graph.asked == []
