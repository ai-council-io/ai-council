"""What knowledge review marked in a project (ADR-195 §6, KC-2.7, KC-2.19, KR-32, R-KR-27, R-KR-44).

Thin: graph-service decides what a verdict marks, holds or applies it, journals it and undoes it;
these routes pass each answer on field for field. The journal is read under `knowledge:view` and
changed — a delta undone — under `knowledge:edit`, because that changes what an entry is delivered
as. Who did it is the signed-in person; the journal names them by id and the listing resolves the id
to a name, best effort, like every author in the knowledge base.

There is no route that applies a held verdict (KR-32): a person confirming the system's verdict is
the form the owner rejected on 2026-10-14. The catalogue of a line's positions (the Marks tab) went
with it; what a reader is told is delivery's to answer, `knowledge-marks` below its instrument.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ClaimDeltaRow,
    ClaimState,
    EntryMark,
    ListClaimDeltasRequest,
    ListEntryClaimsRequest,
    ListEntryMarksRequest,
    ListKnowledgeReviewProposalsRequest,
    RequestClaimReviewsRequest,
    RequestKnowledgeReviewCalibrationRequest,
    UndoClaimDeltaRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.author_enrichment import resolve_authors
from api_gateway.dependencies import require_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import graph_json_read, retry_idempotent_grpc
from api_gateway.schemas.knowledge_review import (
    ClaimDeltaPage,
    EntryClaimsPage,
    EntryClaimsQuery,
    EntryMarksPage,
    EntryMarksQuery,
    ProposalPage,
    RequestedCalibrationResult,
    RequestedReviewsResult,
    RequestReviewsBody,
    UndoDeltaBody,
    UndoDeltaResult,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["knowledge-review"])

_view = Depends(require_project_permission("knowledge", "view"))
_edit = Depends(require_project_permission("knowledge", "edit"))
#: Asking for a review outside the budget spends what the daily budget limits, so it takes the right
#: that SETS the budget — the knowledge review settings are written under `review:edit` (routes/review.py).
_spend = Depends(require_project_permission("review", "edit"))

#: The most rows one page asks for — graph-service caps a page at the same.
_PAGE_MAX = 200


def _verdict(raw: str) -> dict[str, Any]:
    """The reviewer's verdict object as stored — {} when it is not one."""
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _state(state: ClaimState | None) -> dict[str, str] | None:
    if state is None:
        return None
    return {
        "kind": state.kind, "verified_commit": state.verified_commit,
        "diverges_since": state.diverges_since, "divergence": state.divergence,
        "measured_at": state.measured_at, "code_committed_at": state.code_committed_at,
        "written_at": state.written_at, "archived_at": state.archived_at,
        "archive_reason": state.archive_reason, "model": state.model, "review_run": state.review_run,
    }


def _delta(row: ClaimDeltaRow, people: dict[str, dict[str, str]]) -> dict[str, Any]:
    return {
        "fqn": row.fqn, "op": row.op, "entry_fqn": row.entry_fqn, "entry_title": row.entry_title,
        "line_fqn": row.line_fqn, "repo_id": row.repo_id, "branch": row.branch,
        "claim_fqn": row.claim_fqn, "before": _state(row.before), "after": _state(row.after),
        "verdict": _verdict(row.verdict_json), "request_fqn": row.request_fqn,
        "applied_at": row.applied_at,
        # "" — the applier, on its own: no person to name.
        "applied_by": people.get(row.applied_by) if row.applied_by else None,
        "undoes": row.undoes, "undone_at": row.undone_at, "undone_by": row.undone_by,
        "tier": row.tier,
        # Why a held verdict was not applied (KR-32); empty on every applied or undone row.
        "held_because": list(row.held_because),
    }


@router.get(
    "/{project_id}/knowledge-review/journal", response_model=ClaimDeltaPage, dependencies=[_view],
)
async def list_claim_deltas(
    project_id: str,
    request: Request,
    line_fqn: str = Query("", description="One line's deltas, by its address."),
    repo_id: str = Query("", description="One line's deltas, by repository — with branch."),
    branch: str = Query("", description="One line's deltas, by branch — a branch's own, beside its review."),
    entry_fqn: str = Query("", description="One entry's deltas — the history of its positions."),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=_PAGE_MAX),
) -> dict[str, Any]:
    """The journal of applied and undone deltas and of held verdicts, newest first, a page at a time
    (R-KR-27, R-KR-44, KR-32)."""
    pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(lambda: pool.graph.list_claim_deltas(ListClaimDeltasRequest(
            project_id=project_id, line_fqn=line_fqn, repo_id=repo_id, branch=branch,
            entry_fqn=entry_fqn, offset=offset, limit=limit,
        )))
    except GRPCError as exc:
        logger.warning("Reading the knowledge review journal of project %s failed", project_id, exc_info=True)
        raise grpc_error_to_http(exc) from exc
    ids = [row.applied_by for row in resp.deltas if row.applied_by]
    people = {person["id"]: person for person in await resolve_authors(pool, ids)} if ids else {}
    return {
        "deltas": [_delta(row, people) for row in resp.deltas],
        "total": resp.total, "has_more": resp.has_more, "offset": offset,
    }


@router.get(
    "/{project_id}/knowledge-review/proposals", response_model=ProposalPage, dependencies=[_view],
)
async def list_proposals(
    project_id: str,
    request: Request,
    line_fqn: str = Query("", description="One line's proposals, by its address."),
    repo_id: str = Query("", description="One line's proposals, by repository — with branch."),
    branch: str = Query("", description="One line's proposals, by branch."),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=_PAGE_MAX),
) -> dict[str, Any]:
    """Verdicts not applied — not judged yet, held by their second opinion, or undone — with why. Read
    by the branch panel beside a code review (R-KR-44); nothing applies them (KR-32)."""
    pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(lambda: pool.graph.list_knowledge_review_proposals(
            ListKnowledgeReviewProposalsRequest(
                project_id=project_id, line_fqn=line_fqn, repo_id=repo_id, branch=branch,
                offset=offset, limit=limit,
            ),
        ))
    except GRPCError as exc:
        logger.warning("Reading the knowledge review proposals of project %s failed", project_id, exc_info=True)
        raise grpc_error_to_http(exc) from exc
    return {
        "proposals": [
            {
                "request_fqn": p.request_fqn, "entry_fqn": p.entry_fqn, "entry_title": p.entry_title,
                "line_fqn": p.line_fqn, "repo_id": p.repo_id, "branch": p.branch,
                "verdict": _verdict(p.verdict_json), "answered_at": p.answered_at, "model": p.model,
                "confirmed_by": list(p.confirmed_by), "checked_sha": p.checked_sha,
                "application": p.application, "held_because": list(p.held_because),
                "task": p.task, "other_entry_fqn": p.other_entry_fqn,
                "other_entry_title": p.other_entry_title, "tier": p.tier,
            }
            for p in resp.proposals
        ],
        "total": resp.total, "has_more": resp.has_more, "offset": offset,
    }


@router.post(
    "/{project_id}/knowledge-review/requests",
    response_model=RequestedReviewsResult, dependencies=[_spend],
)
async def request_reviews(project_id: str, body: RequestReviewsBody, request: Request) -> dict[str, Any]:
    """A person asks for these entries to be reviewed now — first, and outside the project's daily
    budget (R-KR-53). Retried like a read: asking twice keeps the first asker and time, so a lost
    answer repeated changes nothing."""
    pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(lambda: pool.graph.request_claim_reviews(RequestClaimReviewsRequest(
            project_id=project_id, entry_fqns=body.entry_fqns, requested_by=request.state.user_id,
        )))
    except GRPCError as exc:
        logger.warning("Requesting reviews of %d entries of project %s failed", len(body.entry_fqns), project_id,
                       exc_info=True)
        raise grpc_error_to_http(exc) from exc
    return {
        "requested": list(resp.requested), "not_waiting": list(resp.not_waiting),
        "not_checked_by_code": list(resp.not_checked_by_code),
    }


@router.post(
    "/{project_id}/knowledge-review/calibration/requests",
    response_model=RequestedCalibrationResult, dependencies=[_spend],
)
async def request_calibration(project_id: str, request: Request) -> dict[str, Any]:
    """A person asks for the project's running measurement of its knowledge reviewer to be answered
    now — outside the daily budget, like the reviews above (R-KR-20, R-KR-53). Retried like a read:
    asking twice keeps the first asker and time. A project with no running set answers with an empty
    ``calibration_fqn``; nothing is drawn by an ask."""
    pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(lambda: pool.graph.request_knowledge_review_calibration(
            RequestKnowledgeReviewCalibrationRequest(project_id=project_id, requested_by=request.state.user_id),
        ))
    except GRPCError as exc:
        logger.warning("Requesting the knowledge review calibration of project %s failed", project_id, exc_info=True)
        raise grpc_error_to_http(exc) from exc
    return {
        "calibration_fqn": resp.calibration_fqn, "probes": resp.probes,
        "requested_by": resp.requested_by, "requested_at": resp.requested_at,
    }


@router.post(
    "/{project_id}/knowledge-review/journal/undo",
    response_model=UndoDeltaResult, dependencies=[_edit],
)
async def undo_delta(project_id: str, body: UndoDeltaBody, request: Request) -> dict[str, Any]:
    """Undo one applied delta (R-KR-27). A refusal is an answer with its reason, as 409: the
    journal moved on since the person read it, and the reason says what to undo first."""
    try:
        resp = await request.app.state.grpc_pool.graph.undo_claim_delta(UndoClaimDeltaRequest(
            project_id=project_id, delta_fqn=body.delta_fqn, actor=request.state.user_id,
        ))
    except GRPCError as exc:
        logger.warning("Undoing knowledge review delta %s failed", body.delta_fqn, exc_info=True)
        raise grpc_error_to_http(exc) from exc
    if resp.refused:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"refused": resp.refused, "reason": resp.refusal},
        )
    return {"undone_by": resp.undone_by}


def _mark(mark: EntryMark) -> dict[str, Any]:
    return {
        "entry_fqn": mark.entry_fqn, "title": mark.title, "mark": mark.mark, "commit": mark.commit,
        "divergence": mark.divergence, "of_earlier_text": mark.of_earlier_text,
        "replaced_by": [{"fqn": r.fqn, "title": r.title, "reason": r.reason} for r in mark.replaced_by],
        "declared_replaced_by": [
            {"fqn": r.fqn, "title": r.title, "reason": r.reason} for r in mark.declared_replaced_by
        ],
    }


@router.post("/{project_id}/knowledge-marks", response_model=EntryMarksPage, dependencies=[_view])
async def list_entry_marks(project_id: str, request: Request, body: EntryMarksQuery) -> dict[str, Any]:
    """Which of the named entries review has marked, as a reader's line is told now — the instrument
    KC-4.1's decision is re-measured with (ADR-202, amendment 2026-10-12).

    Thin proxy to graph-service ListEntryMarks, which reads only the entries this caller may see. A
    POST because the list is a session's worth of fqns, too long for a request line; it changes
    nothing, so it is retried like a read.
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(lambda: pool.graph.list_entry_marks(ListEntryMarksRequest(
            project_id=project_id, repo_id=body.repo_id, branch=body.branch, entry_fqns=body.entry_fqns,
            caller_user_id=request.state.user_id,
        )))
    except GRPCError as exc:
        logger.warning("Reading the marks of %d entries of project %s failed", len(body.entry_fqns), project_id,
                       exc_info=True)
        raise grpc_error_to_http(exc) from exc
    return {"marks": [_mark(m) for m in resp.marks], "visible": resp.visible}


@router.post("/{project_id}/knowledge-claims", response_model=EntryClaimsPage, dependencies=[_view])
async def list_entry_claims(project_id: str, request: Request, body: EntryClaimsQuery) -> dict[str, Any]:
    """The `claim` the Knowledge listing carries for each named entry, on the reader's line (KR-47) —
    for a screen that names entries by title from an answer that knows nothing of review.

    Thin proxy to graph-service ListEntryClaims, which reads only the entries this caller may see. A
    POST because the list is a screen's worth of fqns, too long for a request line; it changes
    nothing, so it is retried like a read.
    """
    pool = request.app.state.grpc_pool
    return await graph_json_read(
        lambda: pool.graph.list_entry_claims(ListEntryClaimsRequest(
            project_id=project_id, repo_id=body.repo_id, branch=body.branch, entry_fqns=body.entry_fqns,
            caller_user_id=request.state.user_id,
        )),
        what=f"ListEntryClaims of {len(body.entry_fqns)} entries of project {project_id}",
    )
