"""GET /projects/{id}/review-activity: which lines have a review going or requested (ADR-184).

The list of changes marks a card "Reviewing" or "Review requested" from this one read. What it
carries is DERIVED from the producer, never listed: the response is built by review-service's
own `_line_activities` over activities its own `_running` and `_request_view` built, and every
key they set must be declared by the gateway's schema (a `response_model` is a filter that drops
what it does not name, with no error anywhere).

Also pinned: the route is in the ASSEMBLED app behind `review:view`, a member without the grant
never reaches review-service, a store that could not be read keeps its reason, and a caller-fixable
status is not buried in a 500.
"""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    ListReviewActivityResponse,
    ReviewActivity,
)
from ai_council_proto.ai_council.state.v1 import ReviewRequest as StoredReviewRequest
from ai_council_proto.ai_council.state.v1 import ReviewRequestClosure
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review_activity as module
from api_gateway.routes.review_activity import (
    LineActivitySchema,
    ReviewActivityResponse,
    ReviewActivitySchema,
    ReviewRequestSchema,
)
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient
from review_service.run_registry import RunRecord, RunState
from review_service.servicer import _line_activities, _request_view, _running

#: See `test_a_review_state_survives_the_gateway.py`: betterproto's `Casing` members are
#: plain functions, so the cast names that inconsistency once.
_SNAKE = cast("Casing", snake_case)

_PROJECT = "11111111-1111-1111-1111-111111111111"
_URL = f"/api/v1/projects/{_PROJECT}/review-activity"


class _Review:
    def __init__(self, answer: ListReviewActivityResponse | Exception) -> None:
        self._answer = answer
        self.requests: list[Any] = []

    async def list_review_activity(self, request: Any) -> ListReviewActivityResponse:  # noqa: ANN401
        self.requests.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def _app(review: _Review) -> FastAPI:
    """The router under the app-level dependencies production applies; the grant is
    neutralised here and asserted, unmocked, by the gated tests below."""
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(module.router)
    app.dependency_overrides[module._view.dependency] = lambda: None  # noqa: SLF001
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw",
    )


def _produced(*, unavailable: str = "") -> ListReviewActivityResponse:
    """The listing as review-service builds it: a run going on one line, a request on another,
    a run serving a request on a third — every piece by the producer's own builders."""
    record: RunRecord[Any] = RunRecord(run_id="run-9", project_id=_PROJECT, state=RunState.RUNNING)
    record.progress.planned(14)
    record.progress.answered(5)
    served = _running(record)
    served.request = _request_view(StoredReviewRequest(
        project_id=_PROJECT, repo_id="r1", branch="pull/3", requested_by="user-1",
        requested_at=1_790_000_000, attempts=1, closed_at=1_790_000_600,
        closed_because=ReviewRequestClosure.DISPATCHED, run_id="run-9",
    ))
    waiting = ReviewActivity(request=_request_view(StoredReviewRequest(
        project_id=_PROJECT, repo_id="r1", branch="pull/53279", requested_by="user-1",
        requested_at=1_790_000_000, attempts=2, last_answer="LINE_NOT_ANALYSED",
        last_reason="its analysis has been ordered",
    )))
    lines = _line_activities({
        ("r1", "feat/x"): _running(record),
        ("r1", "pull/53279"): waiting,
        ("r1", "pull/3"): served,
    })
    return ListReviewActivityResponse(lines=lines, unavailable_reason=unavailable)


def test_every_key_the_producer_sets_is_declared_by_the_schema() -> None:
    emitted = _produced(unavailable="state-service is down").to_dict(casing=_SNAKE)

    assert set(emitted) - set(ReviewActivityResponse.model_fields) == set()
    assert emitted["lines"], "the producer built no line — the walk below checks nothing"
    for line in emitted["lines"]:
        assert set(line) - set(LineActivitySchema.model_fields) == set()
        activity = line["activity"]
        assert set(activity) - set(ReviewActivitySchema.model_fields) == set()
        if "request" in activity:
            assert set(activity["request"]) - set(ReviewRequestSchema.model_fields) == set()


@pytest.mark.asyncio
async def test_every_line_arrives_with_what_is_going_on_there() -> None:
    app = _app(_Review(_produced()))

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 200
    lines = {(line["repo_id"], line["branch"]): line["activity"] for line in response.json()["lines"]}
    assert set(lines) == {("r1", "feat/x"), ("r1", "pull/53279"), ("r1", "pull/3")}
    running = lines[("r1", "feat/x")]
    assert (running["run_id"], running["calls_done"], running["calls_total"]) == ("run-9", 5, 14)
    assert running["request"] is None
    waiting = lines[("r1", "pull/53279")]["request"]
    assert waiting == {
        "state": "open", "requested_by": "user-1",
        "requested_at": "2026-09-21T14:13:20+00:00", "attempts": 2,
        "last_reason": "its analysis has been ordered", "closed_at": None, "run_id": "",
    }
    served = lines[("r1", "pull/3")]
    assert served["run_id"] == "run-9"
    assert (served["request"]["state"], served["request"]["run_id"]) == ("dispatched", "run-9")
    assert served["request"]["closed_at"] == "2026-09-21T14:23:20+00:00"


@pytest.mark.asyncio
async def test_requests_that_could_not_be_read_say_so_beside_the_runs_going() -> None:
    app = _app(_Review(_produced(unavailable="the review requests could not be read: down")))

    async with _client(app) as client:
        body = (await client.get(_URL)).json()

    assert body["unavailable_reason"] == "the review requests could not be read: down"
    assert body["lines"], "the runs going are listed even when the requests are unknown"


@pytest.mark.asyncio
async def test_a_caller_fixable_status_is_not_buried_in_a_500() -> None:
    app = _app(_Review(GRPCError(
        GRPCStatus.INVALID_ARGUMENT, "project_id must name a project, not an overlay",
    )))

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 400
    assert "overlay" in response.text


@pytest.mark.asyncio
async def test_the_assembled_app_serves_this_route_behind_review_view() -> None:
    """Registration read off `create_app()` through the walker that sees included routers
    (`app.routes` shows none of them since FastAPI 0.141), and the gate read off the route."""
    from api_gateway.main import create_app
    from api_gateway.response_fidelity import _api_routes

    routes = [r for r in _api_routes(create_app()) if r.path.endswith("/review-activity")]

    assert len(routes) == 1, "the review-activity route is not registered in the app"
    gates = [d.call for d in routes[0].dependant.dependencies]
    assert module._view.dependency in gates, (  # noqa: SLF001
        "the route is not gated on the review:view dependency"
    )


def _gated_app(review: _Review, monkeypatch: pytest.MonkeyPatch, *,
               allowed: bool) -> tuple[FastAPI, list[dict[str, Any]]]:
    """The router with its real gate: only the permission decision is scripted."""
    from api_gateway.authz_cache import permission_cache

    checked: list[dict[str, Any]] = []

    async def _decide(_pool: object, **kwargs: Any) -> bool:  # noqa: ANN401
        checked.append(kwargs)
        return allowed

    monkeypatch.setattr(permission_cache, "check", _decide)
    app = FastAPI()
    pool = MagicMock()
    pool.review = review
    project = MagicMock(id=_PROJECT, owner_id="someone-else", company_id="co-1")
    pool.state.get_project = AsyncMock(return_value=MagicMock(project=project))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(module.router)
    return app, checked


@pytest.mark.asyncio
async def test_a_member_without_the_grant_is_refused_and_the_service_is_not_called(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review = _Review(_produced())
    app, checked = _gated_app(review, monkeypatch, allowed=False)

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 403
    assert review.requests == [], "a refused caller must not learn which lines are being reviewed"
    assert any(
        c.get("feature") == "review" and c.get("action") == "view" for c in checked
    ), f"the gate checked {checked}"


@pytest.mark.asyncio
async def test_a_member_with_the_grant_reaches_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The positive control: a route answering 403 to everyone would pass the test above."""
    review = _Review(_produced())
    app, _ = _gated_app(review, monkeypatch, allowed=True)

    async with _client(app) as client:
        response = await client.get(_URL)

    assert response.status_code == 200
    assert len(review.requests) == 1 and review.requests[0].project_id == _PROJECT
