"""The review marks of the entries a screen names, through the gateway (KR-47).

graph-service decides which entries the caller may see and what review left on each; the gateway is a
thin proxy. What a thin proxy gets wrong here: a key of the answer dropped by the response model (a
screen then draws no badge where the listing draws one), a claim reshaped, the caller or the reader's
line not forwarded, a refusal's sentence thrown away, the wrong grant.

The answer fed to the route is graph-service's OWN: `GraphServiceImpl.list_entry_claims` run over the
dataclass its domain returns, with claims saved from the stand's gateway (KR-42) — never a payload
typed here.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, ListEntryClaimsRequest
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import knowledge_review as route
from api_gateway.schemas.knowledge_review import EntryClaimsPage
from fastapi import FastAPI, Request
from graph_service.audit import NullAuditEmitter
from graph_service.domain import claim_delivery
from graph_service.domain.claim_delivery import ClaimsAsked, EntryClaims
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

PID = "11111111-1111-1111-1111-111111111111"
URL = f"/api/v1/projects/{PID}/knowledge-claims"
FIXTURES = Path(__file__).parents[4] / "ui/src/features/knowledge/lib/__fixtures__/review-claims.json"
SAVED = json.loads(FIXTURES.read_text(encoding="utf-8"))
CLAIMS = {
    f"{PID}::knowledge/note/old": SAVED["superseded"]["claim"],
    f"{PID}::knowledge/note/cache": SAVED["outdated"]["claim"],
    f"{PID}::knowledge/decision/moved": SAVED["other_code_decision"]["claim"],
}


async def _produced(claims: dict[str, dict[str, Any]], visible: int) -> DomainJsonResponse:
    """What graph-service answers, made by its own servicer from the domain's dataclass."""

    async def read(_repo: object, _asked: ClaimsAsked) -> EntryClaims:
        return EntryClaims(visible=visible, claims=claims)

    servicer = GraphServiceImpl(repository=object(), audit=NullAuditEmitter())  # type: ignore[arg-type]
    with patch.object(claim_delivery, "entry_claims", read):
        return await servicer.list_entry_claims(ListEntryClaimsRequest(project_id=PID, entry_fqns=list(claims)))


class _Graph:
    def __init__(self, answer: DomainJsonResponse | Exception) -> None:
        self.asked: list[ListEntryClaimsRequest] = []
        self.answer = answer

    async def list_entry_claims(self, request: ListEntryClaimsRequest) -> DomainJsonResponse:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def allowed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    yield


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


@pytest.mark.asyncio
async def test_every_key_graph_service_sends_is_declared() -> None:
    """Read off the producer's own answer: a key it adds and the page does not declare fails here."""
    produced = json.loads((await _produced(CLAIMS, 3)).json_payload)

    assert set(produced) == set(EntryClaimsPage.model_fields)


@pytest.mark.asyncio
@pytest.mark.usefixtures("allowed")
async def test_the_claims_arrive_whole_for_the_caller_on_the_reader_s_line() -> None:
    graph = _Graph(await _produced(CLAIMS, 7))
    body = {"branch": "feat/x", "repo_id": "r", "entry_fqns": [*CLAIMS, f"{PID}::knowledge/note/unmarked"]}
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json=body)

    assert response.status_code == 200, response.text
    page = response.json()
    assert page == {"claims": CLAIMS, "visible": 7}, "every claim whole, nothing added, nothing reshaped"
    [asked] = graph.asked
    assert (asked.project_id, asked.branch, asked.repo_id, asked.caller_user_id) == (PID, "feat/x", "r", "user-7")
    assert asked.entry_fqns == body["entry_fqns"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("allowed")
async def test_a_refusal_carries_the_server_s_words() -> None:
    graph = _Graph(GRPCError(GRPCStatus.INVALID_ARGUMENT, "10001 entries named; at most 10000 per request"))
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ["e"]})

    assert response.status_code == 400
    assert "at most 10000" in response.text


@pytest.mark.asyncio
async def test_reading_the_claims_needs_knowledge_view(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, grants=())
    graph = _Graph(await _produced(CLAIMS, 3))
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ["e"]})

    assert response.status_code == 403
    assert graph.asked == []
