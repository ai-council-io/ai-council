"""How a project's tickets are distilled, read and written through the gateway (KC-2.18).

review-service owns the settings and the queue; the gateway is a thin proxy over its two RPCs. What
a thin proxy gets wrong here: a field dropped by the response model (a lost ``daily_budget`` reads as
«no limit», a lost ``unusable_reason`` hides a project whose tickets all wait), a queue count turned
into a 0, a write carrying a setting the page did not name, a refusal with the server's sentence
thrown away, and the wrong grant — this answers to the tickets feature, not to the review.

The answers fed to the route are built by review-service's OWN producer
(`_ticket_settings_to_proto`), never typed here.
"""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetTicketDistillSettingsRequest,
    SetTicketDistillSettingsRequest,
    TicketDistillSettingsResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import (
    AgentWorkQueueSchema,
    TicketDistillModelOptionSchema,
    TicketDistillSettingsSchema,
)
from api_gateway.routes.review import router as review_router
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient
from review_service.domain.review_settings import ReviewerOffer
from review_service.domain.ticket_distill_settings import TicketQueue
from review_service.servicer import _ticket_settings_to_proto

pytestmark = pytest.mark.requirement("R-KR-52", "R-KR-53")

_SNAKE = cast("Casing", snake_case)
_PROJECT = "11111111-1111-1111-1111-111111111111"
_URL = f"/api/v1/projects/{_PROJECT}/ticket-distill-settings"
_OFFER = ReviewerOffer.built_in()
_QUEUE = TicketQueue(waiting=40, spent_today=6)
#: A project that set nothing.
_DEFAULTED = _ticket_settings_to_proto({}, _OFFER, _QUEUE)
#: One switched off, with a model and a budget.
_CONTROLLED = _ticket_settings_to_proto(
    {"ticket_distill": {"enabled": False, "model": "claude-opus-5-5", "daily_budget": 10}}, _OFFER, _QUEUE,
)
#: One whose stored model nobody offers.
_STALE = _ticket_settings_to_proto({"ticket_distill": {"model": "claude-opus-4"}}, _OFFER, _QUEUE)
#: One whose queue could not be read.
_QUEUE_UNREAD = _ticket_settings_to_proto({}, _OFFER, "the queue could not be read: state-service is down")


class _Review:
    def __init__(self, answer: TicketDistillSettingsResponse | Exception) -> None:
        self._answer = answer
        self.reads: list[GetTicketDistillSettingsRequest] = []
        self.writes: list[SetTicketDistillSettingsRequest] = []

    async def get_ticket_distill_settings(
        self, request: GetTicketDistillSettingsRequest,
    ) -> TicketDistillSettingsResponse:
        self.reads.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer

    async def set_ticket_distill_settings(
        self, request: SetTicketDistillSettingsRequest,
    ) -> TicketDistillSettingsResponse:
        self.writes.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def _app(review: _Review, *, open_gates: tuple[Any, ...] | None = None) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    gates = (
        (review_module._tickets_view, review_module._tickets_edit)  # noqa: SLF001
        if open_gates is None else open_gates
    )
    for gate in gates:
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw")


def _fields(message: object) -> set[str]:
    return set(type(message).__dataclass_fields__)  # type: ignore[attr-defined]


def test_every_field_review_service_answers_is_declared() -> None:
    assert _fields(_DEFAULTED) == set(TicketDistillSettingsSchema.model_fields)
    assert _fields(_DEFAULTED.models[0]) == set(TicketDistillModelOptionSchema.model_fields)
    assert _fields(_DEFAULTED.queue) == set(AgentWorkQueueSchema.model_fields)


def test_the_fixtures_can_tell_a_lost_field_from_a_default() -> None:
    assert (_CONTROLLED.enabled, _CONTROLLED.model, _CONTROLLED.daily_budget) == (False, "claude-opus-5-5", 10)
    assert (_CONTROLLED.queue.waiting, _CONTROLLED.queue.budget_left) == (40, 4)
    assert _STALE.unusable_reason and _QUEUE_UNREAD.queue.unknown_reason
    assert _QUEUE_UNREAD.queue.waiting is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", [_DEFAULTED, _CONTROLLED, _STALE, _QUEUE_UNREAD],
    ids=["defaulted", "controlled", "stale", "queue-unread"],
)
async def test_the_answer_arrives_with_its_values(answer: TicketDistillSettingsResponse) -> None:
    review = _Review(answer)
    async with _client(_app(review)) as client:
        response = await client.get(_URL)

    assert response.status_code == 200, response.text
    sent = answer.to_pydict(casing=_SNAKE, include_default_values=True)
    sent.setdefault("daily_budget", None)
    for name in ("waiting", "probes_waiting", "spent_today", "budget_left"):
        sent["queue"].setdefault(name, None)
    assert response.json() == sent
    assert review.reads == [GetTicketDistillSettingsRequest(project_id=_PROJECT)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "wire"), [
    ({"enabled": False}, {"enabled": False}),
    ({"daily_budget": 0}, {"daily_budget": 0}),
    ({"model": "claude-opus-5-5", "daily_budget": 25}, {"model": "claude-opus-5-5", "daily_budget": 25}),
], ids=["switch-off", "remove-the-limit", "model-and-budget"])
async def test_a_write_carries_what_it_names_and_leaves_the_rest_unset(
    body: dict[str, Any], wire: dict[str, Any],
) -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json=body)

    assert response.status_code == 200, response.text
    assert review.writes == [SetTicketDistillSettingsRequest(project_id=_PROJECT, **wire)]
    [sent] = review.writes
    for name in {"enabled", "daily_budget"} - set(wire):
        assert getattr(sent, name) is None, f"{name} was sent although the page did not name it"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{}, {"model": "claude-opus-5-5", "second_opinion": ""}], ids=["nothing", "a-field-nobody-reads"],
)
async def test_a_write_that_names_nothing_it_can_change_is_refused_here(body: dict[str, str]) -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json=body)

    assert response.status_code == 422, response.text
    assert review.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "http"), [
    (GRPCStatus.INVALID_ARGUMENT, 400),
    (GRPCStatus.NOT_FOUND, 404),
    (GRPCStatus.UNAVAILABLE, 503),
])
@pytest.mark.parametrize("method", ["get", "put"])
async def test_a_refusal_keeps_the_server_s_sentence(status: GRPCStatus, http: int, method: str) -> None:
    sentence = "the ticket distillation model 'claude-opus-4' is not offered on this installation"
    review = _Review(GRPCError(status, sentence))
    async with _client(_app(review)) as client:
        response = await (client.get(_URL) if method == "get" else client.put(_URL, json={"enabled": False}))

    assert response.status_code == http, response.text
    assert sentence in response.text


@pytest.mark.asyncio
async def test_reading_it_is_reading_the_tickets_and_changing_it_needs_the_tickets_edit_grant() -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review, open_gates=(review_module._tickets_view,))) as client:  # noqa: SLF001
        read = await client.get(_URL)
        refused = await client.put(_URL, json={"enabled": False})
    async with _client(_app(review, open_gates=(review_module._tickets_edit,))) as client:  # noqa: SLF001
        allowed = await client.put(_URL, json={"enabled": False})

    assert read.status_code == 200, read.text
    assert refused.status_code != 200, "a caller holding only tickets:view changed how tickets are distilled"
    assert allowed.status_code == 200, allowed.text
    assert len(review.writes) == 1


def test_the_grants_are_the_tickets_feature_s() -> None:
    """Not the review's: who may read and change the project's tickets decides how they are
    distilled."""
    routes = {
        (route.path, method): route  # type: ignore[attr-defined]
        for route in review_router.routes for method in getattr(route, "methods", ())
    }
    for method, gate in (("GET", review_module._tickets_view), ("PUT", review_module._tickets_edit)):  # noqa: SLF001
        route = routes[("/api/v1/projects/{project_id}/ticket-distill-settings", method)]
        assert gate in route.dependencies  # type: ignore[attr-defined]
