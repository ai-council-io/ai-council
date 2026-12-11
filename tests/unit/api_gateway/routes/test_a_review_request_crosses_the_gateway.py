"""A person asks for knowledge reviews outside the budget, through the gateway (R-KR-53).

graph-service decides which open requests the named entries have and marks them; the gateway is a
thin proxy. What a thin proxy gets wrong here: the asker not forwarded (the queue then cannot say
who spent outside the budget), a list of the answer dropped by the response model (the page then
cannot say which entries no review waits for), a refusal's sentence thrown away — and the wrong
grant. Asking outside the budget spends what the daily budget limits, so it takes the right that
SETS that budget (`review:edit`, the knowledge review settings), not the right to edit knowledge.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    RequestClaimReviewsRequest,
    RequestClaimReviewsResponse,
    RequestKnowledgeReviewCalibrationRequest,
    RequestKnowledgeReviewCalibrationResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import knowledge_review as route
from api_gateway.schemas.knowledge_review import RequestedCalibrationResult, RequestedReviewsResult
from fastapi import FastAPI, Request
from graph_service.domain.claim_review_calibration import CalibrationRequest
from graph_service.domain.claim_review_queue import RequestedReviews
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

pytestmark = pytest.mark.requirement("R-KR-53")

PID = "11111111-1111-1111-1111-111111111111"
URL = f"/api/v1/projects/{PID}/knowledge-review/requests"
ASKED = [f"{PID}::knowledge/note/a", f"{PID}::knowledge/note/b", f"{PID}::knowledge/note/c"]
#: Built from graph-service's own answer dataclass, so a field it learns is a field this hop must carry —
#: every list set to something different, or a hop that dropped one would read the same (R-KR-58).
ANSWER = RequestedReviews(
    requested=[ASKED[0]], not_waiting=[ASKED[1]], not_checked_by_code=[ASKED[2]],
)


class _Graph:
    def __init__(self) -> None:
        self.asked: list[RequestClaimReviewsRequest] = []
        self.answer: RequestClaimReviewsResponse | Exception = RequestClaimReviewsResponse(
            requested=ANSWER.requested, not_waiting=ANSWER.not_waiting,
            not_checked_by_code=ANSWER.not_checked_by_code,
        )

    async def request_claim_reviews(self, request: RequestClaimReviewsRequest) -> RequestClaimReviewsResponse:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Graph]:
    stub_permissions(monkeypatch, allow=[("project_feature", "review")])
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


def test_every_field_graph_service_answers_is_declared() -> None:
    assert set(RequestClaimReviewsResponse.__dataclass_fields__) == set(RequestedReviewsResult.model_fields)
    assert set(RequestedReviews.__dataclass_fields__) == set(RequestedReviewsResult.model_fields)


@pytest.mark.asyncio
async def test_the_request_names_its_asker_and_the_answer_arrives_whole(graph: _Graph) -> None:
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ASKED})

    assert response.status_code == 200, response.text
    assert response.json() == dataclasses.asdict(ANSWER), (
        "every list graph-service answered reaches the caller"
    )
    [asked] = graph.asked
    assert (asked.project_id, asked.entry_fqns, asked.requested_by) == (PID, ASKED, "user-7")


@pytest.mark.asyncio
async def test_a_refusal_carries_the_server_s_words(graph: _Graph) -> None:
    graph.answer = GRPCError(GRPCStatus.INVALID_ARGUMENT, "1001 entries named; at most 1000 per request")
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ASKED})

    assert response.status_code == 400
    assert "at most 1000" in response.text


@pytest.mark.asyncio
async def test_a_request_naming_nothing_is_refused_here(graph: _Graph) -> None:
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": []})

    assert response.status_code == 422
    assert graph.asked == []


@pytest.mark.asyncio
async def test_the_right_to_edit_knowledge_does_not_spend_past_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    graph = _Graph()
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ASKED})

    assert response.status_code == 403
    assert graph.asked == []


@pytest.mark.asyncio
async def test_the_gate_asks_for_the_right_that_sets_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """The knowledge review settings — and so the daily budget — are written under `review:edit`."""
    from api_gateway.authz_cache import permission_cache

    asked: list[tuple[str, str]] = []

    async def record(_pool: object, **kwargs: Any) -> bool:  # noqa: ANN401
        asked.append((kwargs["feature"], kwargs["action"]))
        return (kwargs["feature"], kwargs["action"]) == ("review", "edit")

    monkeypatch.setattr(permission_cache, "check", record)
    graph = _Graph()
    async with _client(_app(graph)) as client:
        response = await client.post(URL, json={"entry_fqns": ASKED})

    assert response.status_code == 200, response.text
    assert ("review", "edit") in asked


# --- a measurement asked for now (R-KR-20) --------------------------------------------------------

CAL_URL = f"/api/v1/projects/{PID}/knowledge-review/calibration/requests"
#: Built from graph-service's own answer dataclass, so a field it learns is a field this hop must carry.
CAL_ANSWER = CalibrationRequest(
    calibration_fqn=f"{PID}::knowledge-review-calibration/20261014T100043678910Z", probes=282,
    requested_by="user-7", requested_at="2026-10-14T10:40:00+00:00",
)


class _CalibrationGraph:
    def __init__(self) -> None:
        self.asked: list[RequestKnowledgeReviewCalibrationRequest] = []
        self.answer: RequestKnowledgeReviewCalibrationResponse | Exception = RequestKnowledgeReviewCalibrationResponse(
            **dataclasses.asdict(CAL_ANSWER),
        )

    async def request_knowledge_review_calibration(
        self, request: RequestKnowledgeReviewCalibrationRequest,
    ) -> RequestKnowledgeReviewCalibrationResponse:
        self.asked.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_every_field_of_a_measurement_asked_for_is_declared() -> None:
    assert set(RequestKnowledgeReviewCalibrationResponse.__dataclass_fields__) == set(
        RequestedCalibrationResult.model_fields,
    )
    assert set(CalibrationRequest.__dataclass_fields__) == set(RequestedCalibrationResult.model_fields)


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-20")
async def test_a_measurement_asked_for_names_its_asker_and_the_answer_arrives_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "review")])
    graph = _CalibrationGraph()
    async with _client(_app(graph)) as client:  # type: ignore[arg-type]
        response = await client.post(CAL_URL)

    assert response.status_code == 200, response.text
    assert response.json() == dataclasses.asdict(CAL_ANSWER)
    [asked] = graph.asked
    assert (asked.project_id, asked.requested_by) == (PID, "user-7")


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-20")
async def test_the_right_to_edit_knowledge_does_not_ask_for_a_measurement_past_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    graph = _CalibrationGraph()
    async with _client(_app(graph)) as client:  # type: ignore[arg-type]
        response = await client.post(CAL_URL)

    assert response.status_code == 403
    assert graph.asked == []


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-20")
async def test_a_refused_measurement_ask_carries_the_server_s_words(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "review")])
    graph = _CalibrationGraph()
    graph.answer = GRPCError(GRPCStatus.INVALID_ARGUMENT, "requested_by is required — a request names who asked")
    async with _client(_app(graph)) as client:  # type: ignore[arg-type]
        response = await client.post(CAL_URL)

    assert response.status_code == 400
    assert "names who asked" in response.text
