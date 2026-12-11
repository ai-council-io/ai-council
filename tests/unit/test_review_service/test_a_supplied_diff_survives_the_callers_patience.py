"""A supplied-diff review answers with a HANDLE, so the findings outlive the call.

## The loss this exists to stop, measured live 2026-09-10

A real run over a 22-line patch produced four findings and the caller received
none of them:

    mcp-server httpx client  gave up at 60 000 ms
    api-gateway logged       200 (61672.1 ms)      <- the handler finished
    ReviewGroupsWorkflow     COMPLETED, 4 findings <- the model was paid and answered

The findings existed, were paid for, and had nowhere to go: the answer travelled
back on the connection that started it, and that connection was the shortest cap
in the path. `RunReview` and `ReviewBranch` already left this shape behind — the
proto says so at `RunReviewResponse` field 8, whose `unavailable_reason` "lost its
writer when the run became a DISPATCH rather than a wait". This road did not.

## Why a handle rather than a bigger number

Raising the client's ceiling was considered for the sibling road and rejected:
the minimum budget is `review_run_budget_seconds(1) = 1590 s`, so a deadline that
could actually hold a run would hang an agent's turn for twenty-six minutes on
one socket — and the next layer with a shorter cap becomes the fourth wall of the
same kind. Three have been found already (nginx generic, nginx scoped, httpx).

## What this file does NOT assert

Nothing about the gateway route or the MCP tool. It drives the servicer, so it
answers "can the answer be read back at all", never "does the agent read it".
The road's other properties — no line is touched, coverage is unmeasurable — keep
their own files; this one owns the shape of the reply.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.review.v1 import ReviewRunState

from .dispatched_run import completed, ended
from .test_a_supplied_diff_has_no_line_to_read_or_write import _request, _servicer


@pytest.mark.asyncio
async def test_the_call_answers_with_a_run_id_rather_than_the_run() -> None:
    """The shape. A caller that stops waiting has something to come back to."""
    handle = await _servicer().review_supplied_diff(_request())

    assert handle.run_id, (
        "the supplied-diff road answered without a run id, so a caller whose "
        "patience runs out before the model does has no way to collect the "
        "findings it already paid for"
    )
    assert handle.unavailable_reason == ""


@pytest.mark.asyncio
async def test_the_findings_are_read_back_by_id_after_the_call_returned() -> None:
    """The subject: the answer survives the call that started it.

    One planted finding, so the assertion is about a payload that travelled
    rather than about an empty list that would look the same on a road that
    produced nothing.
    """
    servicer = _servicer(judge=None)
    handle = await servicer.review_supplied_diff(_request())

    result = await completed(servicer, handle)

    assert result.coverage is not None, (
        "a completed supplied run carried no coverage; the road's own contract "
        "is that coverage is present and UNMEASURABLE, never absent"
    )
    assert result.second_pass is not None


@pytest.mark.asyncio
async def test_a_deployment_with_no_runner_says_so_without_a_run_id() -> None:
    """The control, and it is what keeps the handle honest.

    "No runner configured" is knowable before any work, so it must arrive as an
    EMPTY run id with a reason — not as a run that starts and fails. A caller
    given an id would poll for an answer nobody is producing.
    """
    servicer = _servicer()
    servicer._make_runner = None  # noqa: SLF001 - the deployment fact under test

    handle = await servicer.review_supplied_diff(_request())
    run = await ended(servicer, handle)

    assert not run.started
    assert "runner" in run.not_started_reason, (
        f"the refusal must name what is missing: {run.not_started_reason!r}"
    )
    assert run.state != ReviewRunState.COMPLETED
