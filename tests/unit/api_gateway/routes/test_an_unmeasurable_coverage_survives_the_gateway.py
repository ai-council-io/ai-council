"""The hop where "we cannot measure this" would quietly become "fully covered".

`response_model` is a FILTER: a key it does not declare is dropped with no error,
no warning and no failing test. This gateway has already lost `deleted_at`,
`deleted`, `branches` and `has_more` that way. On this surface the loss would not
hide a number — it would invert a claim.

A run over a diff the CALLER composed reports three things together:

    verdict              "unmeasurable"
    rate                 absent
    unmeasurable_reason  why it is absent

Drop the third and the reader is left with `rate: null`, which they already know
as "the selection was empty" — the opposite meaning. Drop the first as well and
what arrives is a coverage that reads as an ordinary run. That is why the verdict
carries the fact rather than a flag beside it, and why this file asserts both.

**The road moved on 2026-09-10 and this file moved with it.** The supplied-diff
POST used to answer with the report; it now DISPATCHES and answers with a handle,
and the coverage is collected from ``GET /{project_id}/review-runs/{run_id}``. The
subject of this file is unchanged — it is still "can an unmeasurable coverage
reach the caller intact" — so the file follows the subject rather than being
deleted along with the message that used to carry it. A gate that outlives its
subject lies louder than an absent one; a gate that moves with it is the same
gate.

**That move also closes a hole in the read-back road's own gate.**
`test_a_review_state_survives_the_gateway.py` derives its expectations from
`_run_to_proto` over four run outcomes, and its own docstring warns that "a
producer-derived gate is only as wide as the states its scenarios reach". None of
those four is unmeasurable — `unmeasurable_reason` appeared nowhere in that file
— so the key it must not drop was never in a set it compared. This file supplies
that state.

**The expectation is DERIVED from the producer.** `_coverage_to_proto` is
executed over a real domain `Coverage`, and the keys it actually emitted are
compared against the gateway schema. A hand-written key list would be written by
whoever forgot one, and would forget the same one.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewRunResponse,
    ReviewRunHandle,
    ReviewRunState,
    RunReviewResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import CoverageSchema
from api_gateway.routes.review import router as review_router
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from review_service.domain.reconcile import (
    SUPPLIED_LIST_HAS_NO_DENOMINATOR,
    UNMEASURABLE,
    Coverage,
    RuleReach,
)
from review_service.servicer import _coverage_to_proto

_SNAKE: Casing = snake_case  # type: ignore[assignment]

#: A real UUID: `enforce_uuid_path_params` runs app-wide and refuses anything else
#: before the handler is reached.
_PROJECT = "11111111-1111-1111-1111-111111111111"
_RUN = "run-1"
_DISPATCH_URL = f"/api/v1/projects/{_PROJECT}/review-supplied-diff"
_COLLECT_URL = f"/api/v1/projects/{_PROJECT}/review-runs/{_RUN}"

_BODY: dict[str, Any] = {
    "files": [{"operation": "modified", "path": "a.py", "previous_path": ""}],
    "hunks": [{"file_path": "a.py", "new_start": 1, "lines": [" x", "+y"]}],
}


class _Review:
    """A review-service stub answering with real proto messages, both hops.

    The supplied-diff road is now two calls, and the pair is what this file is
    about: the POST mints an id, the GET carries the coverage. A stub that served
    only one of them could not tell a dropped field from a road that never ran.
    """

    def __init__(self, answer: RunReviewResponse) -> None:
        self._answer = answer
        self.requests: list[Any] = []

    async def review_supplied_diff(
        self, request: Any, **_: Any,  # noqa: ANN401
    ) -> ReviewRunHandle:
        self.requests.append(request)
        return ReviewRunHandle(run_id=_RUN, state=ReviewRunState.RUNNING)

    async def get_review_run(
        self, request: Any, **_: Any,  # noqa: ANN401
    ) -> GetReviewRunResponse:
        self.requests.append(request)
        return GetReviewRunResponse(
            state=ReviewRunState.COMPLETED, run_id=_RUN, result=self._answer,
        )


def _app(review: _Review) -> FastAPI:
    """The router under the app-level dependencies production actually applies.

    `GLOBAL_DEPENDENCIES`, never a bare `FastAPI()`: a bare test app once kept 829
    gateway tests green while every WebSocket handshake in production failed.

    The RBAC gate is neutralised HERE because these tests are about the payload,
    not about rights. Keyed on the dependency object rather than its name, so a
    renamed gate fails loudly instead of silently overriding nothing.
    """
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    for gate in (review_module._view, review_module._run):  # noqa: SLF001
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


def _unmeasurable() -> Coverage:
    """What a supplied-diff run really produces, built by the domain itself.

    Every field is set to something a measured run could also carry — four
    selected, all checked, rules recorded — so the ONLY thing distinguishing this
    from a `covered` run is the pair the gateway must not drop.
    """
    return Coverage(
        selected=4, reused=0, checked=4, failed=0, waived=0,
        verdict=UNMEASURABLE, reasons={},
        rule_reach=RuleReach(with_rules=4, without_rules=0, unknown=0),
        unmeasurable_reason=SUPPLIED_LIST_HAS_NO_DENOMINATOR,
    )


def _result(coverage: Coverage) -> RunReviewResponse:
    return RunReviewResponse(coverage=_coverage_to_proto(coverage))


@pytest.mark.asyncio
async def test_the_reason_and_the_verdict_both_reach_the_caller() -> None:
    """The two facts that keep an unmeasurable run from reading as a clean one."""
    app = _app(_Review(_result(_unmeasurable())))

    async with _client(app) as client:
        response = await client.get(_COLLECT_URL)

    assert response.status_code == 200, response.text
    coverage = response.json()["result"]["coverage"]
    assert coverage["verdict"] == UNMEASURABLE
    assert coverage["rate"] is None
    assert coverage["unmeasurable_reason"] == SUPPLIED_LIST_HAS_NO_DENOMINATOR


@pytest.mark.asyncio
async def test_a_measured_coverage_still_crosses_with_its_rate() -> None:
    """The control, and without it every assertion above passes on a dead route.

    A schema that dropped `rate` outright, or a handler that returned a constant,
    would satisfy the test above. This arm can only pass on a route that forwards
    what it was given.
    """
    measured = Coverage(
        selected=4, reused=0, checked=4, failed=0, waived=0,
        verdict="covered", reasons={},
    )
    app = _app(_Review(_result(measured)))

    async with _client(app) as client:
        response = await client.get(_COLLECT_URL)

    coverage = response.json()["result"]["coverage"]
    assert coverage["verdict"] == "covered"
    assert coverage["rate"] == 1.0
    assert coverage["unmeasurable_reason"] == ""


def test_every_key_the_producer_emits_is_declared_by_the_schema() -> None:
    """Derived from `_coverage_to_proto`, not from a list anybody maintains.

    The producer is executed over the coverage a supplied run really makes, and
    the keys it emitted are compared with the schema's declared fields. A field
    added to `Coverage` and forwarded on the wire, but not named here, is dropped
    silently — which is the failure this repository has paid for four times.
    """
    emitted = set(_coverage_to_proto(
        _unmeasurable(),
    ).to_dict(_SNAKE, include_default_values=True))

    undeclared = sorted(emitted - set(CoverageSchema.model_fields))

    assert undeclared == [], (
        f"{undeclared} are emitted by review-service and not declared by "
        "CoverageSchema, so pydantic drops them with no error and no failing "
        "test. Declare them, or say at the site why they must not cross."
    )
    assert "unmeasurable_reason" in emitted, (
        "the producer emitted no `unmeasurable_reason` for a run that cannot "
        "measure its coverage — the walk is broken, and a broken walk makes the "
        "subtraction above empty for every field at once"
    )


@pytest.mark.asyncio
async def test_the_dispatch_forwards_no_line_because_it_has_none() -> None:
    """A branch invented on this road would write into somebody's review state.

    The request built here carries a project and nothing that names a line. The
    assertion is on the message the gateway actually sent, because the refusal
    downstream is only reachable if the field genuinely arrives empty.

    Still on the POST, because that is the hop that builds the request — the
    dispatch is what carries an address, and the read that follows carries only
    an id.
    """
    review = _Review(_result(_unmeasurable()))
    app = _app(review)

    async with _client(app) as client:
        response = await client.post(_DISPATCH_URL, json=_BODY)

    assert response.status_code == 200, response.text
    #: The handle is what a dispatch answers now; asserting it here keeps the
    #: request assertion below from passing on a road that returned an error.
    assert response.json()["run_id"] == _RUN

    sent = review.requests[0]
    assert sent.project_id == _PROJECT
    assert not hasattr(sent, "branch"), (
        "the supplied-diff request grew a `branch` field — two calls with the "
        "same diff may be about different code, so this subject has no name and "
        "must not acquire one"
    )
