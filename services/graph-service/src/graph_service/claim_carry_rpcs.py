"""The carry's two RPCs (KR-12, ADR-195): what the sweep offered, and the carry itself.

A class of their own, mixed into `servicer.GraphServiceImpl`, which only assembles the areas. Thin,
as every handler there: the rule is `claim_carry`'s, the store work `claim_carrying`'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    CarryCandidate,
    CarryClaimReviewsRequest,
    CarryClaimReviewsResponse,
    CarryGround,
    ListCarryCandidatesRequest,
    ListCarryCandidatesResponse,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain import claim_carrying
from graph_service.domain.claim_carry import CARRY_CANDIDATES_PER_PASS

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class ClaimCarryRpcs:
    """`ListCarryCandidates` and `CarryClaimReviews` over the servicer's repository."""

    _repo: Neo4jRepository

    async def list_carry_candidates(
        self, list_carry_candidates_request: ListCarryCandidatesRequest,
    ) -> ListCarryCandidatesResponse:
        """The requests the sweep offered to the carry, with the quotes to read again (KR-12)."""
        req = list_carry_candidates_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if req.limit < 0:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"limit is a count, not {req.limit}")
        candidates, standing = await claim_carrying.list_carry_candidates(
            self._repo, project_id=req.project_id, limit=req.limit or CARRY_CANDIDATES_PER_PASS,
        )
        return ListCarryCandidatesResponse(
            candidates=[
                CarryCandidate(
                    request_fqn=c.request_fqn, entry_fqn=c.entry_fqn, repo_id=c.repo_id, branch=c.branch,
                    sha=c.sha, grounds=[CarryGround(source=g.source, ref=g.ref, quote=g.quote) for g in c.grounds],
                    files=list(c.files),
                )
                for c in candidates
            ],
            standing=standing,
        )

    async def carry_claim_reviews(
        self, carry_claim_reviews_request: CarryClaimReviewsRequest,
    ) -> CarryClaimReviewsResponse:
        """Carry the verdicts whose quotes the orchestrator found; leave the rest to the model (KR-12)."""
        req = carry_claim_reviews_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        report = await claim_carrying.carry_claim_reviews(
            self._repo, project_id=req.project_id,
            findings=[claim_carrying.CarryFinding(v.request_fqn, v.found, v.why) for v in req.verdicts],
        )
        return CarryClaimReviewsResponse(carried=report.carried, refused=report.refused, stale=report.stale)
