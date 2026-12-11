"""The road a BROWSER can take: name a line, and the service measures it itself.

Every review road that existed before this one takes its material from the
caller. `review-run` builds `RunReviewRequest(files=…, hunks=…)` and
`review-supplied-diff` the same — source I5, where the caller has a working tree
and a diff of its own. A browser has neither. It knows a project, a repository
and a branch, and it cannot compute what changed on them; asking it to would mean
either shipping a diff engine to the tab or letting the page send a PARTIAL
change that the run would then store as a review of the whole line.

So the button's road can only be `ReviewBranch`, whose request is an ADDRESS and
nothing more::

    ReviewBranchRequest   project_id  repo_id  branch  [head_sha]

`head_sha` is not material either: it names the commit a caller that RECORDS what
it asked for means (the MR sweep's watermark), so review-service can refuse a line
analysed up to another one (ADR-147, amendment). The page records nothing and
sends none. Nor does it name a model: who reviews is the project's setting, read by
review-service at the start of every run (ADR-165).

The measuring happens where the clone is. That RPC has been built, wired and
gated inside review-service since 2026-09-08 and had, until this file, **zero
production callers** — measured with a control that proves the instrument can
find one::

    grep -rn 'ReviewBranchRequest(' services/ packages/ ui/ | grep -v proto-gen
        -> nothing
    grep -rn 'RunReviewRequest('    services/ packages/ | grep -v proto-gen
        -> api_gateway/routes/review.py:744    the control: a caller IS findable

## What each assertion here is an input for

1  the address travels WHOLE          dropping `repo_id` reviews another repo's
                                      line under this line's name
2  the caller supplies NOTHING        a body that accepted files/hunks would let
                                      a page send half a change and have the run
                                      stored as a review of the line; one that
                                      took a model and ignored it would let the
                                      page believe it chose the reviewer
3  a refusal keeps `run_id` EMPTY     the field the caller branches on; a handle
                                      carrying both a reason and an id sends it
                                      to poll a run that does not exist, read
                                      UNKNOWN, and conclude it lost one
4  the gate is `review:run`           a run spends model time on somebody's
                                      behalf, which is why that grant exists
                                      apart from `review:view`

Assertion 2 is derived from the PROTO, not from a list written here: the body's
fields must be a subset of what `ReviewBranchRequest` can carry, so a future
author who adds `hunks` to the body fails this gate rather than silently
reopening the road this file exists to keep shut. And it is asserted at the DOOR
too: a body carrying material or a model is refused before anything is dispatched.

## What this file does NOT do

It does not prove a review RUNS. That needs the orchestrator's workflow and the
host worker, and this hop cannot see either — it asserts that a dispatch reaches
review-service and that its answer survives the schema. The live half is 5.P.1's
acceptance, not this gate's.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    ReviewBranchRequest,
    ReviewNotStarted,
    ReviewRunHandle,
    ReviewRunState,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import ReviewBranchBody, ReviewRunHandleSchema
from api_gateway.routes.review import router as review_router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

#: A real UUID: `enforce_uuid_path_params` runs app-wide and refuses anything
#: else before the handler is reached.
_PROJECT = "11111111-1111-1111-1111-111111111111"
_REPO = "repo-7"
_BRANCH = "feat/deep/name"
_URL = f"/api/v1/projects/{_PROJECT}/repos/{_REPO}/branches/{_BRANCH}/review-branch"


class _Review:
    """A review-service stub that records the request it was handed."""

    def __init__(self, answer: ReviewRunHandle | Exception) -> None:
        self._answer = answer
        self.requests: list[Any] = []

    async def review_branch(self, request: Any) -> ReviewRunHandle:  # noqa: ANN401
        self.requests.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


def _app(review: _Review, *, gated: bool = False) -> FastAPI:
    """The router under the app-level dependencies production actually applies.

    `GLOBAL_DEPENDENCIES`, never a bare `FastAPI()`: a bare test app once kept
    829 gateway tests green while every WebSocket handshake in production failed.

    `gated=True` leaves the RBAC dependency in place, which is how the grant is
    asserted; the payload tests neutralise it so that one fixture does not answer
    two questions at once.
    """
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    if not gated:
        # Keyed on the dependency object rather than its name, so a renamed gate
        # fails loudly instead of silently overriding nothing.
        for gate in (review_module._view, review_module._run):  # noqa: SLF001
            app.dependency_overrides[gate.dependency] = lambda: None
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


def _dispatched() -> ReviewRunHandle:
    return ReviewRunHandle(
        run_id="run-42", state=ReviewRunState.RUNNING, unavailable_reason="",
    )


@pytest.mark.asyncio
async def test_the_address_of_the_line_travels_whole() -> None:
    """All three address fields reach review-service, the branch with its slashes intact.

    `branch` is a `:path` parameter because a real branch name carries slashes;
    a route that captured only the first segment would review `feat` and report
    it under the name of `feat/deep/name`.
    """
    review = _Review(_dispatched())
    async with _client(_app(review)) as client:
        response = await client.post(_URL)

    assert response.status_code == 200, response.text
    assert len(review.requests) == 1
    sent = review.requests[0]
    assert isinstance(sent, ReviewBranchRequest)
    assert sent.project_id == _PROJECT
    assert sent.repo_id == _REPO
    assert sent.branch == _BRANCH


@pytest.mark.asyncio
async def test_the_handle_survives_the_schema() -> None:
    """The dispatched run's id and state cross the hop, so it can be polled."""
    review = _Review(_dispatched())
    async with _client(_app(review)) as client:
        response = await client.post(_URL)

    body = response.json()
    assert body["run_id"] == "run-42"
    # The enum's NAME, upper case, because `_run_state` publishes names rather
    # than ordinals: the expensive confusion on this surface is UNKNOWN against
    # RUNNING, and an ordinal would put that distinction in a file the reader of
    # the response does not have.
    assert body["state"] == "RUNNING"
    assert body["unavailable_reason"] == ""


@pytest.mark.asyncio
async def test_a_refusal_arrives_with_an_empty_run_id_and_its_reason() -> None:
    """`_no_run`'s discriminator must survive: empty id, and a reason to show.

    A schema that dropped `unavailable_reason` would leave the caller a FAILED
    state with nothing to say; one that invented a `run_id` would send it
    polling a run nobody started.
    """
    review = _Review(ReviewRunHandle(
        run_id="",
        state=ReviewRunState.FAILED,
        unavailable_reason=(
            "this review-service was started without a change measurer"
        ),
    ))
    async with _client(_app(review)) as client:
        response = await client.post(_URL)

    body = response.json()
    assert body["run_id"] == ""
    assert body["state"] == "FAILED"
    assert "change measurer" in body["unavailable_reason"]


@pytest.mark.asyncio
async def test_a_caller_fault_from_the_service_is_not_reported_as_our_failure(
) -> None:
    """An unaddressable line is the caller's to fix, and keeps its message."""
    review = _Review(GRPCError(
        GRPCStatus.INVALID_ARGUMENT,
        "a review addresses one line of development; missing: branch",
    ))
    async with _client(_app(review)) as client:
        response = await client.post(_URL)

    assert response.status_code == 400, response.text
    # The body is `detail: {error, message}` — FastAPI's envelope around this
    # gateway's own two-field error. The server's sentence is what must survive:
    # review-service knows which part of the address was missing and phrased it
    # for a person, and a route-side string would throw that away.
    assert "one line of development" in response.json()["detail"]["message"]


def test_the_caller_supplies_no_material_on_this_road() -> None:
    """The body may carry only what the ADDRESS request can hold.

    Derived from the proto rather than listed here: the day somebody adds
    `files` or `hunks` to this body, that field has nowhere to go in
    `ReviewBranchRequest` and this gate says so — instead of the road quietly
    turning back into I5, where the caller decides what "the change" was.

    The body declares nothing today, which satisfies the subset vacuously; the
    door test below is what shows the emptiness is enforced rather than assumed.
    """
    address_fields = set(ReviewBranchRequest.__dataclass_fields__)
    body_fields = set(ReviewBranchBody.model_fields)

    assert address_fields >= {"project_id", "repo_id", "branch"}, (
        "this gate read the wrong message — the address itself is missing"
    )
    assert body_fields <= address_fields, (
        "this road takes an ADDRESS, not material: "
        f"{sorted(body_fields - address_fields)} cannot travel on "
        "ReviewBranchRequest"
    )


@pytest.mark.asyncio
async def test_who_pressed_travels_from_the_session() -> None:
    """ADR-184: a press refused for now is kept as THIS person's request, served after the
    page is gone — so the person travels, and only from the session the gateway resolved."""
    review = _Review(_dispatched())
    app = _app(review)

    @app.middleware("http")
    async def _session(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "user-7"
        return await call_next(request)

    async with _client(app) as client:
        response = await client.post(_URL)

    assert response.status_code == 200, response.text
    assert review.requests[0].requested_by == "user-7"


@pytest.mark.asyncio
async def test_no_session_sends_nobody_rather_than_a_guess() -> None:
    """The control: without a resolved user nothing is named, and review-service then keeps
    no request — an anonymous one would be served for nobody."""
    review = _Review(_dispatched())
    async with _client(_app(review)) as client:
        await client.post(_URL)

    assert review.requests[0].requested_by == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"hunks": [{"file_path": "a.py", "new_start": 1, "lines": ["+x"]}]},
    {"files": [{"operation": "modified", "path": "a.py"}]},
    {"model": "claude-opus-5"},
    {"requested_by": "someone-else"},
], ids=["hunks", "files", "model", "requested_by"])
async def test_a_body_that_carries_anything_is_refused_at_the_door(
    body: dict[str, object],
) -> None:
    """Refused, not ignored: a page whose hunks or model were dropped in silence
    would believe it had chosen what was reviewed, or by whom (ADR-165) — and a body naming
    who pressed would let one person file a request in another's name (ADR-184)."""
    review = _Review(_dispatched())
    async with _client(_app(review)) as client:
        response = await client.post(_URL, json=body)

    assert response.status_code == 422, response.text
    assert not review.requests, "a body the road does not take started a run"


@pytest.mark.asyncio
async def test_an_empty_body_is_the_address_alone() -> None:
    """The positive control for the refusals above: `{}` is a request, not a fault."""
    review = _Review(_dispatched())
    async with _client(_app(review)) as client:
        response = await client.post(_URL, json={})

    assert response.status_code == 200, response.text
    assert len(review.requests) == 1


@pytest.mark.asyncio
async def test_starting_a_run_needs_the_run_grant_not_the_view_grant() -> None:
    """Dispatching spends model time on somebody's behalf; `review:view` is not enough."""
    review = _Review(_dispatched())
    app = _app(review, gated=True)
    # Only the READ grant is satisfied. If the route were gated on `_view`, this
    # would dispatch a run — which is the whole reason `review:run` exists.
    app.dependency_overrides[review_module._view.dependency] = lambda: None  # noqa: SLF001

    async with _client(app) as client:
        response = await client.post(_URL)

    assert response.status_code != 200, (
        "a caller holding only review:view started a run"
    )
    assert not review.requests, "the run reached review-service without review:run"


def test_the_handle_schema_is_the_one_the_dispatch_road_already_publishes() -> None:
    """One shape for both dispatch roads, so the UI polls with one reader.

    `review-run` and `review-branch` are two ways to start the same kind of run;
    answering them with two schemas would make the page branch on which button
    was pressed rather than on what came back.

    DERIVED from the producer's message rather than listed: the list this replaced
    was written by the author of the previous field and would have been kept by
    whoever forgot the next one — `not_started` arrived in the proto on 2026-09-23,
    and a hand list is exactly where it would have stopped.
    """
    assert set(ReviewRunHandleSchema.model_fields) == set(ReviewRunHandle.__dataclass_fields__)


@pytest.mark.asyncio
async def test_a_refusal_travels_with_the_party_that_repairs_it() -> None:
    """The value crosses as the enum's NAME, like `state`, and an unset one — a run
    WAS started, or an older review-service — crosses as empty rather than as the
    name of a member nobody minted."""
    refused = ReviewRunHandle(
        run_id="", state=ReviewRunState.FAILED,
        unavailable_reason="this line has not been analysed yet ...",
        not_started=ReviewNotStarted.LINE_NOT_ANALYSED,
    )
    async with _client(_app(_Review(refused))) as client:
        body = (await client.post(_URL)).json()
    assert body["not_started"] == "LINE_NOT_ANALYSED"

    async with _client(_app(_Review(_dispatched()))) as client:
        body = (await client.post(_URL)).json()
    assert body["run_id"] == "run-42"
    assert body["not_started"] == "", "a started run has no refusal to name"
