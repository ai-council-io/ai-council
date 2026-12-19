"""The project's choice of knowledge reviewer, read and written through the gateway (R-KR-38, R-KR-39).

review-service owns the choice and the measurements beside it; the gateway is a thin proxy over its
two RPCs. What a thin proxy gets wrong here: a field of the answer dropped by the response model (a
lost ``second_opinion_needed`` reads as «not measured», a lost ``unusable_reason`` hides a project whose
every knowledge review waits), a write carrying more than the model, a refusal with the server's
sentence thrown away, and the wrong grant.

The answers fed to the route are built by review-service's OWN producer
(`_knowledge_settings_to_proto`), never typed here.

## What this file does NOT do

It does not prove the choice reaches a run — that is the orchestrator's
`test_a_knowledge_review_run_answers_for_every_request.py` — nor how a model measured: that is
graph-service's.
"""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetKnowledgeReviewSettingsRequest,
    KnowledgeReviewSettingsResponse,
    SetKnowledgeReviewSettingsRequest,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import (
    AgentWorkQueueSchema,
    KnowledgeReviewModelOptionSchema,
    KnowledgeReviewSettingsSchema,
)
from api_gateway.routes.review import router as review_router
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient
from review_service.domain.knowledge_review_settings import KnowledgeQueue, Measurement, Measurements
from review_service.domain.review_settings import ReviewerOffer
from review_service.servicer import _knowledge_settings_to_proto

pytestmark = pytest.mark.requirement("R-KR-38", "R-KR-52", "R-KR-53")

_SNAKE = cast("Casing", snake_case)
_PROJECT = "11111111-1111-1111-1111-111111111111"
_URL = f"/api/v1/projects/{_PROJECT}/knowledge-review-settings"
_OFFER = ReviewerOffer.built_in()
_MEASURED = Measurements(
    by_model={"claude-opus-5-5": Measurement(
        precision_lower=0.62, probes=325, finished_at="2026-10-01T20:00:00+00:00",
        second_opinion_needed=False, fixture_holds=40, fixture_wrong=0, fixture_outdated=19,
        fixture_outdated_marked=19, fixture_control=True,
    )},
    current_prompt="kr-1a2b3c4d5e6f7a8b",
)
_QUEUE = KnowledgeQueue(
    waiting=12, probes_waiting=3, spent_today=7, probes_today=2, requested=5, read_waiting=4,
    read_window_days=14, waiting_code=9, waiting_pairs=3, taken_today_code=4, taken_today_pairs=1,
)
#: A project that chose nothing, reviewed by the best measured model — no field at its default.
_DEFAULTED = _knowledge_settings_to_proto({}, _OFFER, _MEASURED, _QUEUE)
#: And one whose stored choice is no longer offered.
_STALE = _knowledge_settings_to_proto(
    {"knowledge_review": {"model": "claude-opus-4"}}, _OFFER, _MEASURED, _QUEUE,
)
#: And one with nothing measured: every bound null on the page, never a 0.
_UNMEASURED = _knowledge_settings_to_proto(
    {}, _OFFER, Measurements(current_prompt="kr-1a2b3c4d5e6f7a8b"), _QUEUE,
)
#: And one that switched its review off, named a second opinion and set a budget (KC-2.18).
_CONTROLLED = _knowledge_settings_to_proto(
    {"knowledge_review": {"enabled": False, "second_opinion": "claude-opus-5-5", "daily_budget": 10}},
    _OFFER, _MEASURED, _QUEUE,
)
#: And one that chose NO LIMIT, which since KR-6 is a different state from choosing nothing: the
#: budget is unset on the wire in both, and only `budget_source` tells them apart.
_UNLIMITED = _knowledge_settings_to_proto(
    {"knowledge_review": {"daily_budget": None}}, _OFFER, _MEASURED, _QUEUE,
)
#: And one whose queue review-service could not read: every count null, the reason said.
_QUEUE_UNREAD = _knowledge_settings_to_proto(
    {}, _OFFER, _MEASURED, "the queue could not be read: graph-service is restarting",
)


class _Review:
    def __init__(self, answer: KnowledgeReviewSettingsResponse | Exception) -> None:
        self._answer = answer
        self.reads: list[GetKnowledgeReviewSettingsRequest] = []
        self.writes: list[SetKnowledgeReviewSettingsRequest] = []

    async def get_knowledge_review_settings(
        self, request: GetKnowledgeReviewSettingsRequest,
    ) -> KnowledgeReviewSettingsResponse:
        self.reads.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer

    async def set_knowledge_review_settings(
        self, request: SetKnowledgeReviewSettingsRequest,
    ) -> KnowledgeReviewSettingsResponse:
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
        (review_module._view, review_module._edit)  # noqa: SLF001
        if open_gates is None else open_gates
    )
    for gate in gates:
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw")


def _fields(message: object) -> set[str]:
    return set(type(message).__dataclass_fields__)  # type: ignore[attr-defined]


def _as_sent(answer: KnowledgeReviewSettingsResponse) -> dict[str, Any]:
    return answer.to_pydict(casing=_SNAKE, include_default_values=True)


def test_every_field_review_service_answers_is_declared() -> None:
    assert _fields(_DEFAULTED) == set(KnowledgeReviewSettingsSchema.model_fields)
    assert _fields(_DEFAULTED.models[0]) == set(KnowledgeReviewModelOptionSchema.model_fields)
    assert _fields(_DEFAULTED.queue) == set(AgentWorkQueueSchema.model_fields)


def test_the_fixtures_can_tell_a_lost_field_from_a_default() -> None:
    opus = next(m for m in _DEFAULTED.models if m.id == "claude-opus-5-5")
    assert (_DEFAULTED.model, _DEFAULTED.default_because, _DEFAULTED.default_among) == (
        "claude-opus-5-5", "measured", 1,
    )
    assert (opus.measured, opus.probes, opus.measured_at) == (True, 325, "2026-10-01T20:00:00+00:00")
    assert (opus.second_opinion_needed, opus.fixture_control, opus.fixture_holds) == (False, True, 40), (
        "False is a verdict and None is none: a lost optional bool must not pass as either"
    )
    assert _DEFAULTED.current_prompt_identity
    assert _STALE.chosen and _STALE.unusable_reason
    assert not any(m.measured for m in _UNMEASURED.models)
    assert (_CONTROLLED.enabled, _CONTROLLED.second_opinion, _CONTROLLED.daily_budget) == (
        False, "claude-opus-5-5", 10,
    )
    assert (_CONTROLLED.queue.waiting, _CONTROLLED.queue.probes_waiting) == (12, 3)
    assert (_CONTROLLED.queue.spent_today, _CONTROLLED.queue.budget_left) == (7, 3)
    assert _CONTROLLED.queue.requested == 5
    assert (_CONTROLLED.queue.read_waiting, _CONTROLLED.queue.read_window_days) == (4, 14)
    assert (_CONTROLLED.queue.waiting_code, _CONTROLLED.queue.waiting_pairs) == (9, 3)
    assert (_CONTROLLED.queue.taken_today_code, _CONTROLLED.queue.taken_today_pairs) == (4, 1)
    assert (_DEFAULTED.budget_source, _DEFAULTED.budget_default) == ("default", 150)
    assert _DEFAULTED.daily_budget == 150, "KR-6: a project that chose nothing is capped"
    assert _DEFAULTED.queue.budget_left == 143
    assert _CONTROLLED.budget_source == "chosen"
    assert (_UNLIMITED.daily_budget, _UNLIMITED.budget_source) == (None, "unlimited"), (
        "an unset budget means no limit, and only the source says whether anybody chose it"
    )
    assert _UNLIMITED.queue.budget_left is None, "no limit is not a budget of zero"
    assert _QUEUE_UNREAD.queue.waiting is None and _QUEUE_UNREAD.queue.unknown_reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", [_DEFAULTED, _STALE, _UNMEASURED, _CONTROLLED, _UNLIMITED, _QUEUE_UNREAD],
    ids=["defaulted", "stale", "unmeasured", "controlled", "unlimited", "queue-unread"],
)
async def test_the_answer_arrives_with_its_values(answer: KnowledgeReviewSettingsResponse) -> None:
    review = _Review(answer)
    async with _client(_app(review)) as client:
        response = await client.get(_URL)

    assert response.status_code == 200, response.text
    sent = _as_sent(answer)
    body = response.json()
    for option in sent["models"]:
        # proto3 optional: unset is absent from the dict and null on the page — never zero.
        for name in ("second_opinion_needed", "fixture_control"):
            option.setdefault(name, None)
    sent.setdefault("daily_budget", None)
    for name in ("waiting", "probes_waiting", "spent_today", "probes_today", "budget_left"):
        sent["queue"].setdefault(name, None)
    assert body == sent
    assert review.reads == [GetKnowledgeReviewSettingsRequest(project_id=_PROJECT, include_queue_diagnostics=True)]
    sonnet = next(m for m in body["models"] if m["id"] == "claude-sonnet-5")
    assert (sonnet["measured"], sonnet["second_opinion_needed"]) == (False, None)
    assert not {"precision_lower", "tpr_lower", "fpr_upper"} & set(sonnet), "KR-33: no bound reaches the page"


@pytest.mark.asyncio
async def test_the_write_carries_exactly_the_model() -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json={"model": "claude-opus-5-5"})

    assert response.status_code == 200, response.text
    assert review.writes == [SetKnowledgeReviewSettingsRequest(
        project_id=_PROJECT, model="claude-opus-5-5", include_queue_diagnostics=True,
    )]


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-52", "R-KR-53", "R-KR-51")
@pytest.mark.parametrize(("body", "wire"), [
    ({"enabled": False}, {"enabled": False}),
    ({"daily_budget": 0}, {"daily_budget": 0}),
    ({"daily_budget": 40, "second_opinion": "claude-opus-5-5"},
     {"daily_budget": 40, "second_opinion": "claude-opus-5-5"}),
    ({"second_opinion": ""}, {"second_opinion": ""}),
    ({"no_limit": True}, {"no_limit": True}),
], ids=[
    "switch-off", "back-to-the-default", "budget-and-second-opinion", "second-opinion-off",
    "no-limit",
])
async def test_a_write_carries_what_it_names_and_leaves_the_rest_unset(
    body: dict[str, Any], wire: dict[str, Any],
) -> None:
    """A field left out keeps what is stored only if it reaches review-service UNSET — never as
    False, 0 or "", each of which is a change."""
    review = _Review(_DEFAULTED)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json=body)

    assert response.status_code == 200, response.text
    assert review.writes == [SetKnowledgeReviewSettingsRequest(
        project_id=_PROJECT, include_queue_diagnostics=True, **wire,
    )]
    [sent] = review.writes
    for name in {"enabled", "second_opinion", "daily_budget", "no_limit"} - set(wire):
        assert getattr(sent, name) is None, f"{name} was sent although the page did not name it"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{}, {"model": "claude-opus-5-5", "language": "de"}], ids=["nothing", "a-field-nobody-reads"],
)
async def test_a_write_that_is_not_exactly_a_choice_is_refused_here(body: dict[str, str]) -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json=body)

    assert response.status_code == 422, response.text
    assert review.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "http"), [
    (GRPCStatus.INVALID_ARGUMENT, 400),
    (GRPCStatus.NOT_FOUND, 404),
    (GRPCStatus.FAILED_PRECONDITION, 409),
    (GRPCStatus.UNAVAILABLE, 503),
])
@pytest.mark.parametrize("method", ["get", "put"])
async def test_a_refusal_keeps_the_server_s_sentence(status: GRPCStatus, http: int, method: str) -> None:
    sentence = "how this project's knowledge reviewers measured could not be read: graph-service is restarting"
    review = _Review(GRPCError(status, sentence))
    async with _client(_app(review)) as client:
        response = await (client.get(_URL) if method == "get" else client.put(_URL, json={"model": "x"}))

    assert response.status_code == http, response.text
    assert sentence in response.text


@pytest.mark.asyncio
async def test_reading_the_knowledge_reviewer_is_reading_the_review() -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review, open_gates=(review_module._view,))) as client:  # noqa: SLF001
        response = await client.get(_URL)

    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_changing_the_knowledge_reviewer_needs_the_edit_grant() -> None:
    review = _Review(_DEFAULTED)
    async with _client(_app(review, open_gates=(review_module._view,))) as client:  # noqa: SLF001
        refused = await client.put(_URL, json={"model": "claude-opus-5-5"})
    async with _client(_app(review, open_gates=(review_module._edit,))) as client:  # noqa: SLF001
        allowed = await client.put(_URL, json={"model": "claude-opus-5-5"})

    assert refused.status_code != 200, "a caller holding only review:view changed the knowledge reviewer"
    assert allowed.status_code == 200, allowed.text
    assert len(review.writes) == 1
