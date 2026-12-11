"""Driving a dispatching review road from a test, without hiding what changed.

`RunReview` and `ReviewBranch` answer with a HANDLE and finish in the background,
so a test that wants a run's answer has three steps where it used to have one:
dispatch, wait, read back. This module keeps the three together so every caller
spells them the same way.

**What it deliberately does NOT do is fold the two failure fields into one.** A
run that was never started and a run that started and broke are different facts,
carried by different messages — `ReviewRunHandle.unavailable_reason` against
`GetReviewRunResponse.failure_reason` — and a helper that merged them into a
single ``reason`` would let a test asserting one pass on the other. That is the
exact confusion the two-message shape exists to prevent: the first says "nothing
is coming, here is why", the second says "something ran and could not finish".

**Blind spot, stated where it is read**: `wait_for_run` is in-process, so this
helper only ever drives a servicer this test holds. It says nothing about a run
dispatched into another interpreter, which the registry cannot see either.
"""

from __future__ import annotations

from dataclasses import dataclass

from ai_council_proto.ai_council.review.v1 import (
    GetReviewRunRequest,
    GetReviewRunResponse,
    ReviewRunHandle,
    ReviewRunState,
    RunReviewResponse,
)
from review_service.servicer import ReviewServicer


@dataclass(frozen=True)
class EndedRun:
    """A dispatched run, driven to a terminal state and read back."""

    handle: ReviewRunHandle
    #: `None` EXACTLY when nothing was dispatched — there is no run to read.
    read: GetReviewRunResponse | None

    @property
    def started(self) -> bool:
        return bool(self.handle.run_id)

    @property
    def not_started_reason(self) -> str:
        """Why no run began. Empty for a run that started, whatever it then did."""
        return self.handle.unavailable_reason

    @property
    def failure_reason(self) -> str:
        """Why a started run reached no answer. Empty for one that never began."""
        return self.read.failure_reason if self.read is not None else ""

    @property
    def state(self) -> ReviewRunState:
        return self.read.state if self.read is not None else self.handle.state


async def ended(
    servicer: ReviewServicer,
    handle: ReviewRunHandle,
    *,
    project_id: str = "pid",
) -> EndedRun:
    """Wait for the run this handle names and read it back."""
    if not handle.run_id:
        return EndedRun(handle=handle, read=None)
    await servicer.wait_for_run(handle.run_id)
    read = await servicer.get_review_run(
        GetReviewRunRequest(project_id=project_id, run_id=handle.run_id),
    )
    return EndedRun(handle=handle, read=read)


async def completed(
    servicer: ReviewServicer,
    handle: ReviewRunHandle,
    *,
    project_id: str = "pid",
) -> RunReviewResponse:
    """The answer of a run that finished, or an assertion naming what it did.

    The assertions are here rather than at every call site because a caller that
    forgot them would read `result` as `None` and go on to fail on an attribute,
    which says nothing about WHY the run did not complete.
    """
    run = await ended(servicer, handle, project_id=project_id)
    assert run.started, (
        f"no run was started, so there is no answer to read: "
        f"{run.not_started_reason!r}"
    )
    assert run.read is not None
    assert run.read.state == ReviewRunState.COMPLETED, (
        f"the run ended {run.read.state!r}: {run.failure_reason!r}"
    )
    assert run.read.result is not None, (
        "a COMPLETED run carried no result — the state and the payload disagree"
    )
    return run.read.result
