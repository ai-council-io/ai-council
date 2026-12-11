"""The completion of a check the line left unread — its two RPCs (KR-14, ADR-195).

A class of their own, mixed into `servicer.GraphServiceImpl`, which only assembles the areas. Thin,
as every handler there: the rules are `claim_measure`'s, the store work `claim_measuring`'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    CompletePendingChecksRequest,
    CompletePendingChecksResponse,
    ListPendingChecksRequest,
    ListPendingChecksResponse,
    PendingCheck,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain import claim_measuring

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class ClaimMeasureRpcs:
    """`ListPendingChecks` and `CompletePendingChecks` over the servicer's repository."""

    _repo: Neo4jRepository

    async def list_pending_checks(
        self, list_pending_checks_request: ListPendingChecksRequest,
    ) -> ListPendingChecksResponse:
        """The positions whose check names code never compared, with the two commits to ask git about."""
        req = list_pending_checks_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if req.limit < 0:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"limit is a count, not {req.limit}")
        checks, standing = await claim_measuring.list_pending_checks(
            self._repo, project_id=req.project_id, limit=req.limit or claim_measuring.PENDING_CHECKS_PER_PASS,
        )
        return ListPendingChecksResponse(
            checks=[
                PendingCheck(
                    claim_fqn=c.claim_fqn, request_fqn=c.request_fqn, repo_id=c.repo_id, branch=c.branch,
                    from_sha=c.from_sha, to_sha=c.to_sha,
                )
                for c in checks
            ],
            standing=standing,
        )

    async def complete_pending_checks(
        self, complete_pending_checks_request: CompletePendingChecksRequest,
    ) -> CompletePendingChecksResponse:
        """Complete each check from the files git says did not change; record what it could not read."""
        req = complete_pending_checks_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        report = await claim_measuring.complete_pending_checks(
            self._repo, project_id=req.project_id,
            findings=[
                claim_measuring.CheckFinding(
                    claim_fqn=r.claim_fqn, from_sha=r.from_sha, to_sha=r.to_sha,
                    changed_paths=tuple(r.changed_paths), unreadable=r.unreadable_reason,
                )
                for r in req.results
            ],
        )
        return CompletePendingChecksResponse(
            measured=report.measured, still_pending=report.still_pending, unreadable=report.unreadable,
            stale=report.stale,
        )
