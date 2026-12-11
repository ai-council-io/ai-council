"""The hop where "nobody checked these" would become "checked, nothing wrong".

`response_model` is a FILTER, and this gateway has already lost four fields that
way. Here the loss would not hide a number — it would authorise a publication.

The design's rule is that a run whose second pass did not happen may go into
somebody else's merge request only with a person confirming each comment. A
publisher reads exactly two things to decide:

    outcome            performed / not_performed / skipped
    dropped_by_model   a number, or ABSENT when there was no verdict

Drop the second and `0` says "checked, nothing refuted" for a run nothing
checked. Drop the first and every run looks alike. So both are asserted, and the
control asserts a `performed` run still crosses with its zero — without it a
schema that dropped the field outright would satisfy every other assertion here.

**The road moved on 2026-09-10 and this file moved with it.** The supplied-diff
POST used to answer with the report; it now DISPATCHES, and the second-pass state
is collected from ``GET /{project_id}/review-runs/{run_id}``. The subject is
unchanged, so the file follows it rather than being deleted with the message it
used to ride in.

**And the read-back road needed this state.** Its own gate
(`test_a_review_state_survives_the_gateway.py`) derives what must be declared
from `_run_to_proto` over four run outcomes, none of which sets `second_pass` —
the word appeared nowhere in that file. `to_dict` omits an unset field, so the
key was never in a set that gate compared. This file is where that state enters.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewRunResponse,
    ReviewRunState,
    RunReviewResponse,
    SecondPass,
    SecondPassOutcome,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import router as review_router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

_PROJECT = "11111111-1111-1111-1111-111111111111"
_RUN = "run-1"
_URL = f"/api/v1/projects/{_PROJECT}/review-runs/{_RUN}"


class _Review:
    def __init__(self, second_pass: SecondPass | None) -> None:
        self._answer = RunReviewResponse(second_pass=second_pass)

    async def get_review_run(
        self, request: Any, **_: Any,  # noqa: ANN401, ARG002
    ) -> GetReviewRunResponse:
        return GetReviewRunResponse(
            state=ReviewRunState.COMPLETED, run_id=_RUN, result=self._answer,
        )


def _app(review: _Review) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool
    app.include_router(review_router)
    for gate in (review_module._view, review_module._run):  # noqa: SLF001
        app.dependency_overrides[gate.dependency] = lambda: None
    return app


async def _collect(second_pass: SecondPass | None) -> dict[str, Any]:
    async with AsyncClient(
        transport=ASGITransport(app=_app(_Review(second_pass)), raise_app_exceptions=False),
        base_url="http://gw",
    ) as client:
        response = await client.get(_URL)
    assert response.status_code == 200, response.text
    return response.json()["result"]


@pytest.mark.asyncio
async def test_a_pass_that_never_ran_crosses_saying_so() -> None:
    """The state a publisher must not mistake for a clean check."""
    result = await _collect(SecondPass(
        outcome=SecondPassOutcome.SKIPPED,
        reason="no second-pass judge is configured on this deployment",
        dropped_mechanically=2,
    ))

    assert result["second_pass"]["outcome"] == "skipped"
    assert result["second_pass"]["dropped_by_model"] is None
    assert "no second-pass judge" in result["second_pass"]["reason"]
    # The mechanical half is a measurement and crosses as one.
    assert result["second_pass"]["dropped_mechanically"] == 2


@pytest.mark.asyncio
async def test_a_pass_that_ran_and_removed_nothing_crosses_with_its_zero() -> None:
    """The control. Without it a schema that dropped the field passes above.

    `0` here is the one answer that lets a run be published unconfirmed, so it has
    to be reachable and it has to be distinguishable from the absence above.
    """
    result = await _collect(SecondPass(
        outcome=SecondPassOutcome.PERFORMED, dropped_by_model=0,
    ))

    assert result["second_pass"]["outcome"] == "performed"
    assert result["second_pass"]["dropped_by_model"] == 0
    assert result["second_pass"]["reason"] == ""


@pytest.mark.asyncio
async def test_a_result_with_no_pass_carries_none_rather_than_an_empty_one() -> None:
    """Absent stays absent. An empty object would claim a pass was recorded."""
    result = await _collect(None)

    assert result["second_pass"] is None
