"""Git as the arbiter of a shift — its two RPCs (KR-17, ADR-195).

A class of their own, mixed into `servicer.GraphServiceImpl`, which only assembles the areas. Thin,
as every handler there: the rules are `claim_confirm`'s, the store work `claim_confirming`'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    ConfirmRaisesRequest,
    ConfirmRaisesResponse,
    ListUnconfirmedRaisesRequest,
    ListUnconfirmedRaisesResponse,
    UnconfirmedRaise,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain import claim_confirming

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class ClaimConfirmRpcs:
    """`ListUnconfirmedRaises` and `ConfirmRaises` over the servicer's repository."""

    _repo: Neo4jRepository

    async def list_unconfirmed_raises(
        self, list_unconfirmed_raises_request: ListUnconfirmedRaisesRequest,
    ) -> ListUnconfirmedRaisesResponse:
        """The standing code tasks git has not judged, with the two commits to ask it about."""
        req = list_unconfirmed_raises_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if req.limit < 0:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"limit is a count, not {req.limit}")
        raises, standing = await claim_confirming.list_unconfirmed_raises(
            self._repo, project_id=req.project_id,
            limit=req.limit or claim_confirming.UNCONFIRMED_RAISES_PER_PASS,
        )
        return ListUnconfirmedRaisesResponse(
            raises=[
                UnconfirmedRaise(
                    request_fqn=r.request_fqn, claim_fqn=r.claim_fqn, repo_id=r.repo_id, from_sha=r.from_sha,
                    to_sha=r.to_sha,
                )
                for r in raises
            ],
            standing=standing,
        )

    async def confirm_raises(self, confirm_raises_request: ConfirmRaisesRequest) -> ConfirmRaisesResponse:
        """Keep each task git confirms, close each it does not, leave what it could not read."""
        req = confirm_raises_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        report = await claim_confirming.confirm_raises(
            self._repo, project_id=req.project_id,
            findings=[
                claim_confirming.RaiseFinding(
                    request_fqn=f.request_fqn, from_sha=f.from_sha, to_sha=f.to_sha,
                    changed_paths=tuple(f.changed_paths), unreadable=f.unreadable_reason,
                )
                for f in req.findings
            ],
        )
        return ConfirmRaisesResponse(
            confirmed=report.confirmed, unconfirmed=report.unconfirmed, unreadable=report.unreadable,
            stale=report.stale, closed=report.closed,
        )
