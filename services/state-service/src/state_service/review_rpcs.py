"""The review RPCs: watermarks, the MR sweep's last look (ADR-147) and the review requests (ADR-184)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, TypeVar

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    GetMrSweepRequest,
    GetMrSweepResponse,
    GetReviewRequestRequest,
    GetReviewRequestResponse,
    ListMrReviewWatermarksRequest,
    ListMrReviewWatermarksResponse,
    ListOpenReviewRequestsRequest,
    ListOpenReviewRequestsResponse,
    MrReviewWatermark,
    MrSweepMergeRequest,
    MrSweepOutcome,
    MrSweepRepository,
    MrSweepRepositoryState,
    RecordMrSweepRequest,
    RecordMrSweepResponse,
    RecordReviewRequestRequest,
    ReviewRequestClosure,
    SettleReviewRequestRequest,
    SettleReviewRequestResponse,
    StampMrReviewDispatchedRequest,
    StampMrReviewDispatchedResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ReviewRequest as ProtoReviewRequest,
)

from state_service.models import (
    REVIEW_REQUEST_DISPATCHED,
    REVIEW_REQUEST_EXPIRED,
    REVIEW_REQUEST_REFUSED,
    ProjectMrReviewWatermark,
    ProjectMrSweepMergeRequest,
    ProjectMrSweepRepository,
    ReviewRequest,
)
from state_service.review_storage import (
    SWEPT_REPOSITORY_READ,
    MrSweepSnapshot,
    SweptMergeRequest,
    SweptRepository,
)
from state_service.wire_time import _unix

if TYPE_CHECKING:
    from state_service.repository import StateRepository


#: A review request's closing on the wire and in the table (ADR-184); ``None`` is OPEN.
_CLOSURE_TO_PROTO: dict[str | None, ReviewRequestClosure] = {
    None: ReviewRequestClosure.UNSPECIFIED,
    REVIEW_REQUEST_DISPATCHED: ReviewRequestClosure.DISPATCHED,
    REVIEW_REQUEST_REFUSED: ReviewRequestClosure.REFUSED,
    REVIEW_REQUEST_EXPIRED: ReviewRequestClosure.EXPIRED,
}
_CLOSURE_FROM_PROTO: dict[ReviewRequestClosure, str | None] = {
    proto: stored for stored, proto in _CLOSURE_TO_PROTO.items()
}


def _require(request: object, *fields: str) -> None:
    """INVALID_ARGUMENT naming the first empty field: a caller bug, said by name."""
    for name in fields:
        if not (getattr(request, name, "") or "").strip():
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, f"{name} is required")


def _seconds(moment: datetime | None) -> int:
    return int(moment.timestamp()) if moment else 0


def _review_request_to_proto(row: ReviewRequest) -> ProtoReviewRequest:
    """One review request on the wire; times as unix seconds, 0 = never."""
    return ProtoReviewRequest(
        id=row.id,
        project_id=row.project_id,
        repo_id=row.repo_id,
        branch=row.branch,
        requested_by=row.requested_by,
        requested_at=_seconds(row.requested_at),
        attempts=row.attempts or 0,
        last_answer=row.last_answer or "",
        last_reason=row.last_reason or "",
        last_tried_at=_seconds(row.last_tried_at),
        closed_at=_seconds(row.closed_at),
        closed_because=_CLOSURE_TO_PROTO[row.closed_because],
        run_id=row.run_id or "",
    )


def _mr_review_watermark_to_proto(row: ProjectMrReviewWatermark) -> MrReviewWatermark:
    """One watermark row on the wire.

    `project_id` is deliberately NOT carried: the caller asked about one project
    and holds it already, so repeating it would invite a reader to compare the
    two and branch on a disagreement that cannot happen.
    """
    return MrReviewWatermark(
        repo_id=row.repo_id,
        provider_mr_id=row.provider_mr_id,
        reviewed_head_sha=row.reviewed_head_sha,
        review_run_id=row.review_run_id or "",
        dispatched_at=(
            int(row.dispatched_at.timestamp()) if row.dispatched_at else 0
        ),
    )


#: The two vocabularies of the MR sweep's record (ADR-147), each stored as a lower-cased
#: member name and read back through the same enum.
_SweepEnum = TypeVar("_SweepEnum", MrSweepRepositoryState, MrSweepOutcome)


def _named_member(enum_cls: type[_SweepEnum], value: object) -> _SweepEnum:
    """The member *value* names, or the enum's UNSPECIFIED when it names none.

    `==` on the value, never identity: betterproto leaves an ASSIGNED enum field as a
    raw `int` and a DEFAULTED one as the member (AF-228). A value from a newer producer
    lands on UNSPECIFIED, which the writer refuses by name rather than storing blind.
    """
    for member in enum_cls:
        if member.value == int(value):  # type: ignore[call-overload]
            return member
    return enum_cls(0)


def _stored_member(enum_cls: type[_SweepEnum], stored: str) -> _SweepEnum:
    """Read a stored lower-cased member name back through the enum it came from."""
    for member in enum_cls:
        if str(member.name).lower() == stored:
            return member
    return enum_cls(0)


def _swept_repository(repo: MrSweepRepository) -> SweptRepository:
    """One repository of a RecordMrSweep request, or INVALID_ARGUMENT naming what is wrong."""
    repo_id = (repo.repo_id or "").strip()
    state = _named_member(MrSweepRepositoryState, repo.state)
    if not repo_id or state == MrSweepRepositoryState.UNSPECIFIED:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"a swept repository needs its id and a state it could be in; got "
            f"repo_id={repo_id!r}, state={int(repo.state)}",
        )
    return SweptRepository(
        repo_id=repo_id,
        state=str(state.name).lower(),
        cause=repo.cause or "",
        open_merge_requests=max(0, repo.open_merge_requests),
        capped=bool(repo.capped),
    )


def _swept_merge_request(mr: MrSweepMergeRequest, read: set[str]) -> SweptMergeRequest:
    """One merge request of a RecordMrSweep request, or INVALID_ARGUMENT.

    A merge request of a repository this look did not READ is refused: its rows would
    replace nothing, and storing it would present a look that could not ask the forge
    as one that did.
    """
    provider_mr_id = (mr.provider_mr_id or "").strip()
    outcome = _named_member(MrSweepOutcome, mr.outcome)
    if not provider_mr_id or outcome == MrSweepOutcome.UNSPECIFIED:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"a swept merge request needs its forge id and an outcome; got "
            f"provider_mr_id={provider_mr_id!r}, outcome={int(mr.outcome)}",
        )
    if mr.repo_id not in read:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"merge request {provider_mr_id} names repository {mr.repo_id!r}, which "
            f"this look did not read",
        )
    return SweptMergeRequest(
        repo_id=mr.repo_id,
        provider_mr_id=provider_mr_id,
        outcome=str(outcome.name).lower(),
        number=mr.number,
        title=mr.title or "",
        source_branch=mr.source_branch or "",
        head_sha=mr.head_sha or "",
        web_url=mr.web_url or "",
        opened_at=datetime.fromtimestamp(mr.opened_at, UTC) if mr.opened_at > 0 else None,
        cause=mr.cause or "",
    )


def _swept_repository_to_proto(row: ProjectMrSweepRepository) -> MrSweepRepository:
    return MrSweepRepository(
        repo_id=row.repo_id,
        state=_stored_member(MrSweepRepositoryState, row.state),
        cause=row.cause or "",
        # 0 on the wire for "no count"; the proto says the field means something only
        # when READ, and the gateway turns it into an absence for every other state.
        open_merge_requests=row.open_merge_requests or 0,
        capped=bool(row.capped),
        observed_at=_unix(row.observed_at),
    )


def _swept_merge_request_to_proto(
    row: ProjectMrSweepMergeRequest, watermark: ProjectMrReviewWatermark | None,
) -> MrSweepMergeRequest:
    return MrSweepMergeRequest(
        repo_id=row.repo_id,
        provider_mr_id=row.provider_mr_id,
        number=row.number,
        title=row.title or "",
        source_branch=row.source_branch or "",
        head_sha=row.head_sha or "",
        web_url=row.web_url or "",
        opened_at=_unix(row.opened_at),
        outcome=_stored_member(MrSweepOutcome, row.outcome),
        cause=row.cause or "",
        observed_at=_unix(row.observed_at),
        reviewed_head_sha=watermark.reviewed_head_sha if watermark else "",
        review_run_id=(watermark.review_run_id or "") if watermark else "",
        review_dispatched_at=_unix(watermark.dispatched_at) if watermark else 0,
    )


def _mr_sweep_to_proto(snapshot: MrSweepSnapshot) -> GetMrSweepResponse:
    return GetMrSweepResponse(
        swept=True,
        swept_at=_unix(snapshot.sweep.swept_at),
        interval_seconds=snapshot.sweep.interval_seconds,
        failure=snapshot.sweep.failure or "",
        repositories=[_swept_repository_to_proto(r) for r in snapshot.repositories],
        merge_requests=[
            _swept_merge_request_to_proto(mr, mark) for mr, mark in snapshot.merge_requests
        ],
    )


class ReviewRpcs:
    """The review watermark, MR sweep and review request RPCs."""

    _repo: StateRepository

    async def list_mr_review_watermarks(
        self, list_mr_review_watermarks_request: ListMrReviewWatermarksRequest
    ) -> ListMrReviewWatermarksResponse:
        """Which heads this project has already had a review dispatched for.

        An empty list means "no review has been dispatched here yet" — never
        "the sweep has not run". This table records merge requests, not sweep
        runs; a sweep that found nothing writes nothing to it. Conflating the two
        is how `branch_sync_run` came to report 196 project-state rows as failed
        passes.
        """
        project_id = (list_mr_review_watermarks_request.project_id or "").strip()
        if not project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        rows = await self._repo.list_mr_review_watermarks(project_id)
        return ListMrReviewWatermarksResponse(
            watermarks=[_mr_review_watermark_to_proto(r) for r in rows],
        )

    async def stamp_mr_review_dispatched(
        self, stamp_mr_review_dispatched_request: StampMrReviewDispatchedRequest
    ) -> StampMrReviewDispatchedResponse:
        """Record a review that WAS dispatched. The order is the protection.

        An empty `reviewed_head_sha` is refused rather than stored: a dispatch
        names a head, so an empty one is a caller that lost the value, and
        storing it would make the next sweep skip this merge request as already
        reviewed — silently, for as long as that head stands.
        """
        req = stamp_mr_review_dispatched_request
        for name in ("project_id", "repo_id", "provider_mr_id", "reviewed_head_sha"):
            if not (getattr(req, name, "") or "").strip():
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT, f"{name} is required",
                )
        row = await self._repo.stamp_mr_review_dispatched(
            project_id=req.project_id,
            repo_id=req.repo_id,
            provider_mr_id=req.provider_mr_id,
            reviewed_head_sha=req.reviewed_head_sha,
            review_run_id=req.review_run_id or "",
        )
        return StampMrReviewDispatchedResponse(
            watermark=_mr_review_watermark_to_proto(row),
        )

    async def record_mr_sweep(
        self, record_mr_sweep_request: RecordMrSweepRequest
    ) -> RecordMrSweepResponse:
        """Replace what the MR sweep last saw of a project with this look (ADR-147).

        Refused as INVALID_ARGUMENT is only what a caller bug produces: no project, a
        repository or merge request without its id, an unspecified state or outcome, and
        a merge request of a repository this look did not READ. Everything else is stored
        as said — the sweep is the witness, and this handler does not second-guess it.
        """
        req = record_mr_sweep_request
        project_id = (req.project_id or "").strip()
        if not project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        repositories = [_swept_repository(r) for r in req.repositories]
        read = {r.repo_id for r in repositories if r.state == SWEPT_REPOSITORY_READ}
        merge_requests = [_swept_merge_request(m, read) for m in req.merge_requests]
        recorded = await self._repo.record_mr_sweep(
            project_id=project_id,
            interval_seconds=max(0, req.interval_seconds),
            failure=req.failure or "",
            repositories=repositories,
            merge_requests=merge_requests,
        )
        return RecordMrSweepResponse(recorded=recorded)

    async def get_mr_sweep(
        self, get_mr_sweep_request: GetMrSweepRequest
    ) -> GetMrSweepResponse:
        """The MR sweep's last look at a project, each merge request beside its watermark.

        `swept=False` when the sweep never looked — never a zeroed answer, which would
        read as a look that found nothing open.
        """
        project_id = (get_mr_sweep_request.project_id or "").strip()
        if not project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        snapshot = await self._repo.get_mr_sweep(project_id)
        if snapshot is None:
            return GetMrSweepResponse(swept=False)
        return _mr_sweep_to_proto(snapshot)

    async def record_review_request(
        self, record_review_request_request: RecordReviewRequestRequest
    ) -> ProtoReviewRequest:
        """Open a person's request to review a line, or refresh the line's open one.

        Refused as INVALID_ARGUMENT: a line without its project, repository or name, and an
        ask without the person who made it — the sweep asks for itself and records nothing here.
        """
        req = record_review_request_request
        _require(req, "project_id", "repo_id", "branch", "requested_by")
        try:
            row = await self._repo.record_review_request(
                project_id=req.project_id, repo_id=req.repo_id, branch=req.branch,
                requested_by=req.requested_by, last_answer=req.last_answer or "",
                last_reason=req.last_reason or "",
            )
        except ValueError as exc:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, str(exc)) from exc
        return _review_request_to_proto(row)

    async def settle_review_request(
        self, settle_review_request_request: SettleReviewRequestRequest
    ) -> SettleReviewRequestResponse:
        """Close the line's open request, or note an attempt; `settled` False when none is open."""
        req = settle_review_request_request
        _require(req, "project_id", "repo_id", "branch")
        try:
            settled = await self._repo.settle_review_request(
                project_id=req.project_id, repo_id=req.repo_id, branch=req.branch,
                close_as=_CLOSURE_FROM_PROTO[req.close_as], run_id=req.run_id or "",
                last_answer=req.last_answer or "", last_reason=req.last_reason or "",
                tried_at=req.tried_at or 0,
            )
        except (ValueError, KeyError) as exc:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, str(exc)) from exc
        if not settled.settled or settled.request is None:
            return SettleReviewRequestResponse(settled=False)
        return SettleReviewRequestResponse(
            settled=True, request=_review_request_to_proto(settled.request),
        )

    async def list_open_review_requests(
        self, list_open_review_requests_request: ListOpenReviewRequestsRequest
    ) -> ListOpenReviewRequestsResponse:
        """The open requests, oldest first, bounded — and how many are open in all.

        A limit that is not above zero is refused: an unbounded tick is exactly what the
        caller's bound exists to prevent.
        """
        req = list_open_review_requests_request
        try:
            page = await self._repo.list_open_review_requests(
                project_id=(req.project_id or "").strip(), limit=req.limit,
            )
        except ValueError as exc:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, str(exc)) from exc
        return ListOpenReviewRequestsResponse(
            requests=[_review_request_to_proto(row) for row in page.requests],
            open_total=page.open_total,
        )

    async def get_review_request(
        self, get_review_request_request: GetReviewRequestRequest
    ) -> GetReviewRequestResponse:
        """The line's open request, else its last closed within a day; `found` False: none."""
        req = get_review_request_request
        _require(req, "project_id", "repo_id", "branch")
        row = await self._repo.get_review_request(
            project_id=req.project_id, repo_id=req.repo_id, branch=req.branch,
        )
        if row is None:
            return GetReviewRequestResponse(found=False)
        return GetReviewRequestResponse(found=True, request=_review_request_to_proto(row))
