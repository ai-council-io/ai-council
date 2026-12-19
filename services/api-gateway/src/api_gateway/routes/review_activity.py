"""What is going on with a line's review RIGHT NOW (ADR-184): a run going, and a person's request.

The review page used to know a run was going only while it held the run's id in React state:
a reload or a visit to another change lost it, and a press of Review that could not start yet
lived on only in the tab that pressed (keycloak !53279, 2026-09-29). review-service now says
both — the run going for a line and the request waiting for it — on every state read and in
one listing per project, and this module carries them to the browser.

**What this does NOT do:** decide anything. Whether a request is open, whether a run is going,
why a request waits — review-service says, in its own words, and they cross as they came. A
request's state crosses as the lower-cased NAME of the proto value, read off the generated
enum, so a state added to the proto reaches the page without this module being opened.
"""

from __future__ import annotations

from ai_council_proto.ai_council.review.v1 import (
    ListReviewActivityRequest,
    ReviewActivity,
    ReviewRequestState,
)
from fastapi import APIRouter, Depends, Request
from grpclib import GRPCError
from pydantic import BaseModel, Field

from api_gateway.dependencies import require_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.wire_time import unix_moment

router = APIRouter(prefix="/api/v1/projects", tags=["review"])

#: Reading what is going on is reading review state: the same grant as the state itself.
_view = Depends(require_project_permission("review", "view"))


class ReviewRequestSchema(BaseModel):
    """A person's press of Review that could not start a run yet — or how it ended."""

    #: ``open`` (waiting for its analysis), ``dispatched``, ``refused`` or ``expired``.
    state: str
    #: The id of the user who pressed last.
    requested_by: str = ""
    requested_at: str | None = None
    #: How often the MR sweep asked review-service for it since.
    attempts: int = 0
    #: review-service's own sentence for the last refusal, or why it closed.
    last_reason: str = ""
    #: ``None`` while it is open.
    closed_at: str | None = None
    #: The run it started, when it closed as dispatched.
    run_id: str = ""


class ReviewActivitySchema(BaseModel):
    """The run going for a line and the request for it; empty fields where nothing is."""

    #: A run of this line going now; empty when none is.
    run_id: str = ""
    #: Its progress in model calls (ADR-169); both 0 until anything is planned.
    calls_done: int = 0
    calls_total: int = 0
    #: ``None``: nobody asked for this line in the last day.
    request: ReviewRequestSchema | None = None
    #: Non-empty when the request could not be READ — a different fact from nobody asking.
    request_unreadable_reason: str = ""
    incomplete_run_id: str | None = None


def _request_state(value: object) -> str:
    """The request's state as its lower-cased proto name; ``""`` for a value this build lacks."""
    for member in ReviewRequestState:
        if member.value == int(value):  # type: ignore[call-overload]
            return (member.name or "").lower()
    return ""


def review_activity(activity: ReviewActivity | None) -> ReviewActivitySchema | None:
    """The activity on the wire, with its absences kept.

    ``None`` stays ``None``: an absent activity is a review-service that does not say (one
    built before ADR-184), and an empty schema would tell the page "nothing is going on".
    """
    if activity is None:
        return None
    request = activity.request
    return ReviewActivitySchema(
        run_id=activity.run_id,
        calls_done=activity.calls_done,
        calls_total=activity.calls_total,
        request=None if request is None else ReviewRequestSchema(
            state=_request_state(request.state),
            requested_by=request.requested_by,
            requested_at=unix_moment(request.requested_at),
            attempts=request.attempts,
            last_reason=request.last_reason,
            closed_at=unix_moment(request.closed_at),
            run_id=request.run_id,
        ),
        request_unreadable_reason=activity.request_unreadable_reason,
        incomplete_run_id=activity.incomplete_run_id,
    )


class LineActivitySchema(BaseModel):
    repo_id: str
    branch: str
    activity: ReviewActivitySchema | None = None


class ReviewActivityResponse(BaseModel):
    """Every line of the project with a run going or a request open."""

    lines: list[LineActivitySchema] = Field(default_factory=list)
    #: Non-empty when the requests could not be read: the runs going are still listed, and
    #: the page says requests are unknown rather than absent.
    unavailable_reason: str = ""


@router.get(
    "/{project_id}/review-activity",
    response_model=ReviewActivityResponse,
    dependencies=[_view],
)
async def list_review_activity(project_id: str, request: Request) -> ReviewActivityResponse:
    """Which lines of this project have a review going or requested — what the list marks.

    One read for the whole list, the reason `review-queue` is one read: asking per card would
    be a hundred requests to find two lines.
    """
    try:
        response = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.list_review_activity(
                ListReviewActivityRequest(project_id=project_id),
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    return ReviewActivityResponse(
        lines=[
            LineActivitySchema(
                repo_id=line.repo_id,
                branch=line.branch,
                activity=review_activity(line.activity),
            )
            for line in response.lines
        ],
        unavailable_reason=response.unavailable_reason,
    )
