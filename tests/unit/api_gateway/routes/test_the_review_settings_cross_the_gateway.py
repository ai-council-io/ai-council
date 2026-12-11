"""The project's choice of reviewer, read and written through the gateway (ADR-165).

review-service owns the choice: it is the one reader of the ``review`` section of a
project's settings and the one that refuses a value nobody offers. The gateway is a
thin proxy over its two RPCs, and what it can get wrong is exactly what a thin proxy
gets wrong on this project:

1  a field of the answer dropped by the response model — the settings page draws its
   choices from ``models`` and ``languages``, so a dropped list is an empty select;
   a dropped ``unusable_reason`` is a project whose every review is refused while
   the page shows a healthy choice;
2  the write carrying more or less than the person chose;
3  a refusal with the server's sentence thrown away, or a server fault sent back as
   something the caller should repeat;
4  the wrong grant — reading the choice is reading the review; changing it re-reviews
   every file on the next run, which is configuring code review (``review:edit``,
   the grant of the Auto-review switch).

The answer the tests feed the route is built by review-service's OWN producer
(`_settings_to_proto`), never written here: a list of fields typed in this file would
be written by whoever forgot one and would forget the same one.

## What this file does NOT do

It does not prove that the choice REACHES a run — that is review-service's
`test_every_road_reviews_with_the_projects_choice.py` — nor that state-service keeps
it: that is the adapter's own test and the smoke leg.
"""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewSettingsRequest,
    ReviewRunHandle,
    ReviewRunState,
    ReviewSettingsResponse,
    SetReviewSettingsRequest,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import (
    ReviewLanguageOptionSchema,
    ReviewModelOptionSchema,
    ReviewSettingsSchema,
)
from api_gateway.routes.review import router as review_router
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient
from review_service.domain.review_settings import ReviewerOffer
from review_service.servicer import _settings_to_proto

#: betterproto annotates `to_pydict(casing: Casing)` and makes every `Casing` member a
#: plain function; the cast names that once (see the review-state gate).
_SNAKE = cast("Casing", snake_case)

#: A real UUID: `enforce_uuid_path_params` runs app-wide and refuses anything else.
_PROJECT = "11111111-1111-1111-1111-111111111111"
_URL = f"/api/v1/projects/{_PROJECT}/review-settings"

#: What review-service answers for a project that chose Opus 5.5 writing German — a
#: choice no default equals, so a route that invented defaults cannot pass by luck.
#: What an installation that names no models offers (ADR-166).
_OFFER = ReviewerOffer.built_in()
_CHOSEN = _settings_to_proto(
    {"review": {"model": "claude-opus-5-5", "language": "de"}}, _OFFER,
)
#: And for a project whose stored choice is no longer offered.
_STALE = _settings_to_proto({"review": {"model": "claude-opus-4", "language": "en"}}, _OFFER)


class _Review:
    """A review-service stub that records what it was asked and answers as scripted."""

    def __init__(self, answer: ReviewSettingsResponse | Exception) -> None:
        self._answer = answer
        self.reads: list[GetReviewSettingsRequest] = []
        self.writes: list[SetReviewSettingsRequest] = []

    async def get_review_settings(
        self, request: GetReviewSettingsRequest,
    ) -> ReviewSettingsResponse:
        self.reads.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer

    async def set_review_settings(
        self, request: SetReviewSettingsRequest,
    ) -> ReviewSettingsResponse:
        self.writes.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def _app(review: _Review, *, open_gates: tuple[Any, ...] | None = None) -> FastAPI:
    """The router under the app-level dependencies production applies.

    ``open_gates`` names the grants this caller holds; ``None`` holds every one, so
    the payload tests answer one question each.
    """
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    gates = (
        (review_module._view, review_module._edit)  # noqa: SLF001
        if open_gates is None else open_gates
    )
    # Keyed on the dependency object rather than its name, so a renamed gate fails
    # loudly instead of silently overriding nothing.
    for gate in gates:
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


def _fields(message: object) -> set[str]:
    return set(type(message).__dataclass_fields__)  # type: ignore[attr-defined]


def _as_sent(answer: ReviewSettingsResponse) -> dict[str, Any]:
    """The producer's answer as JSON with EVERY field, defaults included — the
    gateway sends them all, and a default is exactly what a lost field reads as."""
    return answer.to_pydict(casing=_SNAKE, include_default_values=True)


# --- 1. the answer survives the schema ----------------------------------------------


def test_every_field_review_service_answers_is_declared() -> None:
    """Derived from the producer's messages, one level at a time."""
    assert _fields(_CHOSEN) == set(ReviewSettingsSchema.model_fields)
    assert _fields(_CHOSEN.models[0]) == set(ReviewModelOptionSchema.model_fields)
    assert _fields(_CHOSEN.languages[0]) == set(ReviewLanguageOptionSchema.model_fields)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [_CHOSEN, _STALE], ids=["chosen", "stale"])
async def test_the_answer_arrives_with_its_values(answer: ReviewSettingsResponse) -> None:
    """Values, not key sets: a field declared and never assigned would cross as its
    default — `chosen: false` for a project that chose, an empty reason for one whose
    every review is refused."""
    review = _Review(answer)
    async with _client(_app(review)) as client:
        response = await client.get(_URL)

    assert response.status_code == 200, response.text
    assert response.json() == _as_sent(answer)
    assert review.reads == [GetReviewSettingsRequest(project_id=_PROJECT)]


def test_the_fixtures_can_tell_a_lost_field_from_a_default() -> None:
    """The positive control for the value test: every field carries something its
    default does not, in at least one of the two answers."""
    assert _CHOSEN.chosen is True
    assert _STALE.unusable_reason
    assert (_CHOSEN.model, _CHOSEN.language) == ("claude-opus-5-5", "de")
    assert any(m.is_default for m in _CHOSEN.models)
    assert any(lang.is_default for lang in _CHOSEN.languages)
    assert all(m.label for m in _CHOSEN.models)
    assert all(lang.name for lang in _CHOSEN.languages)


# --- 2. the write carries exactly the choice --------------------------------------


@pytest.mark.asyncio
async def test_the_write_carries_exactly_what_was_chosen() -> None:
    review = _Review(_CHOSEN)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json={"model": "claude-opus-5-5", "language": "de"})

    assert response.status_code == 200, response.text
    assert review.writes == [SetReviewSettingsRequest(
        project_id=_PROJECT, model="claude-opus-5-5", language="de",
    )]
    assert response.json() == _as_sent(_CHOSEN)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"model": "claude-opus-5-5"},
    {"language": "de"},
    {"model": "claude-opus-5-5", "language": "de", "second_pass_model": "x"},
], ids=["no-language", "no-model", "a-field-nobody-reads"])
async def test_a_write_that_is_not_exactly_a_choice_is_refused_here(
    body: dict[str, str],
) -> None:
    """Half a choice would be completed by a default nobody picked; a field nobody
    reads would let a caller believe it chose something that is not a setting."""
    review = _Review(_CHOSEN)
    async with _client(_app(review)) as client:
        response = await client.put(_URL, json=body)

    assert response.status_code == 422, response.text
    assert review.writes == [], "a write nobody could have meant reached review-service"


# --- 3. refusals keep their owner and their sentence -------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "http"), [
    (GRPCStatus.INVALID_ARGUMENT, 400),
    (GRPCStatus.NOT_FOUND, 404),
    (GRPCStatus.FAILED_PRECONDITION, 409),
    (GRPCStatus.UNAVAILABLE, 503),
])
@pytest.mark.parametrize("method", ["get", "put"])
async def test_a_refusal_keeps_the_servers_sentence(
    status: GRPCStatus, http: int, method: str,
) -> None:
    sentence = "the review model 'claude-opus-4' is not offered; choose one of ..."
    review = _Review(GRPCError(status, sentence))
    async with _client(_app(review)) as client:
        if method == "get":
            response = await client.get(_URL)
        else:
            response = await client.put(
                _URL, json={"model": "claude-opus-5-5", "language": "de"},
            )

    assert response.status_code == http, response.text
    assert sentence in response.text


# --- 4. the grants ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reading_the_choice_is_reading_the_review() -> None:
    review = _Review(_CHOSEN)
    app = _app(review, open_gates=(review_module._view,))  # noqa: SLF001
    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 200, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["view", "run"])
async def test_changing_the_choice_needs_the_edit_grant(held: str) -> None:
    """A new reviewer re-reviews every file on the next run: configuring code review,
    not reading it and not starting one run."""
    review = _Review(_CHOSEN)
    gate = review_module._view if held == "view" else review_module._run  # noqa: SLF001
    async with _client(_app(review, open_gates=(gate,))) as client:
        response = await client.put(_URL, json={"model": "claude-opus-5-5", "language": "de"})

    assert response.status_code != 200, f"a caller holding only review:{held} changed the reviewer"
    assert review.writes == []


@pytest.mark.asyncio
async def test_the_edit_grant_alone_does_change_it() -> None:
    """The positive control for the two refusals above."""
    review = _Review(_CHOSEN)
    app = _app(review, open_gates=(review_module._edit,))  # noqa: SLF001
    async with _client(app) as client:
        response = await client.put(_URL, json={"model": "claude-opus-5-5", "language": "de"})

    assert response.status_code == 200, response.text
    assert len(review.writes) == 1


# --- 5. no road lets a caller name the reviewer ----------------------------------------


_LINE = f"/api/v1/projects/{_PROJECT}/repos/repo-7/branches/feat/x"
_DIFF = {
    "files": [{"operation": "modified", "path": "a.py"}],
    "hunks": [{"file_path": "a.py", "new_start": 1, "lines": ["+x"]}],
}
#: Every road that starts a review, with the body its caller legitimately sends.
_ROADS: dict[str, tuple[str, dict[str, Any]]] = {
    "review_branch": (f"{_LINE}/review-branch", {}),
    "run_review": (f"{_LINE}/review-run", {"base_sha": "b" * 40, **_DIFF}),
    "review_supplied_diff": (f"/api/v1/projects/{_PROJECT}/review-supplied-diff", _DIFF),
}


class _Dispatch:
    """Review-service's three dispatch RPCs; each records its call and starts a run."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def _started(self, name: str) -> ReviewRunHandle:
        self.calls.append(name)
        return ReviewRunHandle(run_id="run-1", state=ReviewRunState.RUNNING)

    async def review_branch(self, request: object) -> ReviewRunHandle:
        return await self._started("review_branch")

    async def run_review(self, request: object) -> ReviewRunHandle:
        return await self._started("run_review")

    async def review_supplied_diff(self, request: object) -> ReviewRunHandle:
        return await self._started("review_supplied_diff")


def _dispatch_app(review: _Dispatch) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    app.dependency_overrides[review_module._run.dependency] = lambda: None  # noqa: SLF001
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("road", sorted(_ROADS))
async def test_a_caller_that_names_a_model_is_refused_on_every_road(road: str) -> None:
    """Refused, never ignored: a caller that asked for Opus and was reviewed by the
    project's Sonnet would read the findings as Opus's."""
    url, body = _ROADS[road]
    review = _Dispatch()
    async with _client(_dispatch_app(review)) as client:
        response = await client.post(url, json={**body, "model": "claude-opus-5"})

    assert response.status_code == 422, response.text
    assert "model" in response.text
    assert review.calls == [], f"{road} started a run under a reviewer the caller named"


@pytest.mark.asyncio
@pytest.mark.parametrize("road", sorted(_ROADS))
async def test_the_same_body_without_a_model_starts_the_run(road: str) -> None:
    """The positive control: the refusal above is about the model and nothing else."""
    url, body = _ROADS[road]
    review = _Dispatch()
    async with _client(_dispatch_app(review)) as client:
        response = await client.post(url, json=body)

    assert response.status_code == 200, response.text
    assert review.calls == [road]
