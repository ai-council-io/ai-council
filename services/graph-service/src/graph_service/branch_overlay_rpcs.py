"""Branch overlay RPCs: what a sweep inferred about a repository's branches and the conditions it
inferred them under, the close of one overlay recompute (prune, then watermark), an overlay ordered
by a caller outside this service (ADR-146), and a project's branch graph for the UI.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.graph.v1 import (
    BranchInferenceRecord,
    DemandBranchOverlayRequest,
    DemandBranchOverlayResponse,
    DomainJsonResponse,
    FinishOverlayRecomputeRequest,
    FinishOverlayRecomputeResponse,
    GetBranchInferenceRequest,
    GetBranchInferenceResponse,
    OverlayOrderRefused,
    ProjectRequest,
    RecordBranchInferenceRequest,
    RecordBranchInferenceResponse,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain import branch_inference, branches, overlay_prune
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp

logger = logging.getLogger(__name__)


class BranchOverlayRpcs:
    """A repository's branch overlays and inference cache, over the servicer's repository."""

    _repo: Neo4jRepository

    async def get_branch_inference(
        self, get_branch_inference_request: GetBranchInferenceRequest,
    ) -> GetBranchInferenceResponse:
        """What the last sweep inferred for this repository, and under what conditions.

        Thin: the rule that decides what may be REUSED lives in
        ``ai_council_shared.branch_inference``, beside the caller that owns the git questions.
        This side stores and returns.
        """
        req = get_branch_inference_request
        cache = await branch_inference.read_inference(
            self._repo, project_id=req.project_id, repo_id=req.repo_id,
        )
        return GetBranchInferenceResponse(
            records=[
                BranchInferenceRecord(
                    name=str(row.get("name") or ""),
                    branch_tip=str(row.get("branch_tip") or ""),
                    parent=str(row.get("parent") or ""),
                    hops=int(row.get("hops") or 0),
                    answered_at=int(row.get("answered_at") or 0),
                    tip_since=int(row.get("tip_since") or 0),
                )
                for row in cache.records
            ],
            recorded=cache.recorded,
            default_branch=cache.default_branch,
            shallow=cache.shallow,
            recipe=cache.recipe,
            landed=cache.landed,
        )

    async def record_branch_inference(
        self, record_branch_inference_request: RecordBranchInferenceRequest,
    ) -> RecordBranchInferenceResponse:
        """Write one batch of a sweep's answers. See ``branch_inference.record_inference``.

        A batch without a recipe is refused before anything is touched: every batch vouches for
        the conditions its answers were computed under, and one that cannot say would store
        answers nobody can vouch for — the state the next batch has to drop.
        """
        req = record_branch_inference_request
        if not req.recipe:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "a branch-inference batch must name the recipe its answers were computed under "
                "(ADR-106): nothing was written",
            )
        written, dropped = await branch_inference.record_inference(
            self._repo,
            project_id=req.project_id,
            repo_id=req.repo_id,
            records=[
                {
                    "name": rec.name,
                    "branch_tip": rec.branch_tip,
                    "parent": rec.parent,
                    "hops": rec.hops,
                    "answered_at": rec.answered_at,
                    "tip_since": rec.tip_since,
                }
                for rec in req.records
            ],
            finished=req.finished,
            default_branch=req.default_branch,
            shallow=req.shallow,
            recipe=req.recipe,
        )
        return RecordBranchInferenceResponse(written=written, dropped=dropped)

    async def finish_overlay_recompute(
        self, finish_overlay_recompute_request: FinishOverlayRecomputeRequest,
    ) -> FinishOverlayRecomputeResponse:
        """Close one branch-overlay recompute: prune, then move the watermark.

        One method rather than two RPCs because the order is the safety
        property, and this is the only place it can be enforced:

        * prune then watermark — a crash in between leaves the watermark BEHIND
          the overlay, so the next run rescans from an older commit. Wasteful,
          and it corrects itself.
        * watermark then prune — a crash in between leaves the overlay holding
          nodes for files that no longer differ while the watermark claims it is
          current. Nothing revisits it. Silent, and permanent.

        The watermark is therefore never written first, and never written at all
        if the prune raises.

        A missing tip is refused before anything is touched: pruning an overlay
        we cannot then stamp leaves it trimmed against a base nobody can name,
        and every later run would trim it again from the same stale point. An
        empty ``keep_paths``, by contrast, is a real answer — the branch no
        longer differs from its base — and empties the overlay as it should.

        ``base_sha`` is the SECOND half of the watermark and the fix for the
        defect ADR-064 named as open: an overlay is a difference between two
        commits, so a stamp that records only the branch leaves a moved base
        invisible forever. It is NOT refusable, unlike ``tip_sha``: a caller that
        cannot name the base still produced a real overlay, and the missing stamp
        makes the branch stale on the base axis at the next sweep — the safe
        direction. Refusing would throw away the recompute that just ran.
        """
        req = finish_overlay_recompute_request
        missing = [
            field
            for field, value in (
                ("project_id", req.project_id),
                ("repo_id", req.repo_id),
                ("branch", req.branch),
                ("overlay_id", req.overlay_id),
                ("tip_sha", req.tip_sha),
            )
            if not value
        ]
        if missing:
            refused = (
                f"overlay recompute needs {', '.join(missing)} — refusing rather "
                "than pruning an overlay that cannot be stamped afterwards"
            )
            logger.warning("finish_overlay_recompute refused: %s", refused)
            return FinishOverlayRecomputeResponse(refused=refused)

        pruned = await overlay_prune.prune_overlay(
            self._repo,
            overlay_id=req.overlay_id,
            keep_paths=list(req.keep_paths),
        )
        await branches.set_overlay_watermark(
            self._repo,
            project_id=req.project_id,
            repo_id=req.repo_id,
            name=req.branch,
            sha=req.tip_sha,
            base_sha=req.base_sha,
            base_branch=req.base_branch,
            recipe=req.recipe,
        )
        logger.info(
            "overlay recompute closed: branch=%s overlay=%s tip=%s "
            "pruned=%d/%d keep=%d",
            req.branch, req.overlay_id, req.tip_sha,
            pruned.get("by_path", 0), pruned.get("orphans", 0),
            len(req.keep_paths),
        )
        return FinishOverlayRecomputeResponse(
            pruned_by_path=pruned.get("by_path", 0),
            pruned_orphans=pruned.get("orphans", 0),
        )

    async def demand_branch_overlay(
        self, demand_branch_overlay_request: DemandBranchOverlayRequest,
    ) -> DemandBranchOverlayResponse:
        """Order a branch's overlay for a caller outside this service (ADR-146).

        The mark is the one the reader path already writes when it hits a stale
        overlay (ADR-075, `_overlay_lag_for_reader`); this RPC exists because the
        caller that most needs an overlay — a review of a branch nobody has
        analysed — reads the graph through the read-only Query RPC and could not
        place it. The branch-overlay sweep takes demanded branches first,
        whatever the age of their last commit.

        The answer says whether the order LANDED, read off the rows the MATCH
        returned rather than off the query having run: a branch the graph does not
        have matches nothing and writes nothing, and review-service turns this
        answer into "its analysis has been ordered" for a person to wait on.

        And an order no pass would honour is refused rather than written: the base
        line, a merged, deleted or never-pushed line are decided by the same rule
        the pass filters by (`branches.why_no_pass_builds`), and the refusal comes
        back as a value, so the caller never reads "ordered" off a branch that is
        never analysed.
        """
        req = demand_branch_overlay_request
        missing = [
            field
            for field, value in (
                ("project_id", req.project_id),
                ("repo_id", req.repo_id),
                ("branch", req.branch),
            )
            if not value
        ]
        if missing:
            return DemandBranchOverlayResponse(
                demanded=False,
                reason=f"an overlay order needs {', '.join(missing)}; nothing was written",
                refused=OverlayOrderRefused.INCOMPLETE,
            )
        order = await branches.order_overlay(
            self._repo, project_id=req.project_id, repo_id=req.repo_id, name=req.branch,
        )
        if order.placed:
            logger.info(
                "overlay ordered: project=%s repo=%s branch=%s",
                req.project_id, req.repo_id, req.branch,
            )
            return DemandBranchOverlayResponse(demanded=True)
        if order.refused == branches.NOT_IN_GRAPH:
            return DemandBranchOverlayResponse(
                demanded=False,
                reason=(
                    f"the graph has no branch {req.branch} in repository {req.repo_id}, "
                    "so there is nothing to order an analysis for"
                ),
                refused=OverlayOrderRefused.NOT_IN_GRAPH,
            )
        refused = (
            OverlayOrderRefused.BASE_LINE
            if order.refused == branches.NOT_BUILT_BASE_LINE
            else OverlayOrderRefused.NOT_A_LIVE_LINE
        )
        return DemandBranchOverlayResponse(
            demanded=False,
            reason=f"{req.branch} is not analysed by any branch-overlay pass: {order.why}",
            refused=refused,
        )

    async def get_branches(self, request: ProjectRequest) -> DomainJsonResponse:
        """Branch graph of a project, for the UI (ADR-061 B1.6.a)."""
        return _json_resp(
            {"branches": await branches.list_project_branches(
                self._repo, request.project_id,
            )},
        )
