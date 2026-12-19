"""Branch sync RPCs: one repository's branch set reconciled from a sweep (ADR-061), what the sweep
then makes possible — deferred anchors completed, unanchored entries bound to the default branch,
overlays of vanished branches dropped, the overlays to recompute ordered — and the re-admission of
anchors written under an earlier incarnation of a live branch (ADR-167), the points of anchors only git
can place (ADR-233, BR-3.1c), and where branches left their lines and merges reached theirs (BR-3.2).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ai_council_proto.ai_council.graph.v1 import (
    BaseQuestion,
    ForkQuestion,
    LineJournal,
    LineObservation,
    ListLineCutoffsRequest,
    ListLineCutoffsResponse,
    ListStaleAnchorsRequest,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsRequest,
    ListUnplacedAnchorsResponse,
    MergeQuestion,
    PlaceAnchorsRequest,
    PlaceAnchorsResponse,
    ReadmitAnchorsRequest,
    ReadmitAnchorsResponse,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
    StaleAnchor,
    StaleOverlay,
    SyncBranchesRequest,
    SyncBranchesResponse,
    UnplacedLine,
    UnplacedWork,
)
from ai_council_proto.ai_council.graph.v1 import BranchSpec as BranchSpecMessage
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import anchor_points, anchors, branches, line_cutoffs, reader_bases
from graph_service.domain.review_retention import DROP_MARKS_OF_LINE
from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


@dataclass
class _SweepOverlays:
    """What a sweep found for the recompute trigger, held back included.

    Carried as one object so the two counters cannot be dropped on the way out:
    they are the only thing standing between a bounded work list and a silent
    cap that reads as "nothing else lags".
    """

    overlays: list[StaleOverlay] = field(default_factory=list)
    deferred: int = 0
    dormant: int = 0
    inactive: int = 0


def _branch_spec(b: BranchSpecMessage) -> branches.BranchSpec:
    """One branch a sweep reported, as the domain writes it — every field the message declares."""
    return branches.BranchSpec(
        name=b.name,
        tip_sha=b.tip_sha,
        tip_committed_at=b.tip_committed_at,
        status=b.status or branches.BRANCH_STATUS_ACTIVE,
        parent=b.parent,
        parent_inferred=b.parent_inferred,
        is_default=b.is_default,
        is_base=b.is_base,
        merge_request=b.merge_request,
        own_work_sha=b.own_work_sha,
        own_work_seen_at=b.own_work_seen_at,
        merge_proof=b.merge_proof,
        tip_move=b.tip_move, parent_unknown=b.parent_unknown,
    )



def _cutoff_answers(req: RecordLineCutoffsRequest) -> line_cutoffs.CutoffAnswers:
    """The proto's answers as the domain records them."""
    return line_cutoffs.CutoffAnswers(
        forks=tuple(
            line_cutoffs.ForkAnswer(
                branch=f.branch, branch_tip=f.branch_tip, line=f.line, line_seq=f.line_seq, fork_sha=f.fork_sha,
                seq=f.seq, sha=f.sha, unknown=f.unknown,
            )
            for f in req.forks
        ),
        merges=tuple(
            line_cutoffs.MergeAnswer(
                source_fqn=m.source_fqn, target=m.target, target_seq=m.target_seq, seq=m.seq, sha=m.sha,
                unknown=m.unknown,
            )
            for m in req.merges
        ),
        bases=tuple(
            reader_bases.BaseAnswer(
                line=b.line, base_sha=b.base_sha, line_seq=b.line_seq, seq=b.seq, sha=b.sha, unknown=b.unknown,
            )
            for b in req.bases
        ),
    )

class BranchSyncRpcs:
    """A repository's branch sweep and what follows it, over the servicer's repository."""

    _repo: Neo4jRepository

    async def sync_branches(
        self, sync_branches_request: SyncBranchesRequest,
    ) -> SyncBranchesResponse:
        """Reconcile one repository's branch set (ADR-061, B1.2.b).

        Thin: the sweep's rules — authoritative for the repository, refuses an
        empty report, never downgrades ``merged`` to ``deleted`` — live in the
        domain, where they are testable without a servicer.
        """
        req = sync_branches_request
        logger.info(
            "sync_branches: project_id=%s repo_id=%s branches=%d merges=%d",
            req.project_id, req.repo_id, len(req.branches), len(req.merges),
        )
        result = await branches.sync_branches(
            self._repo,
            project_id=req.project_id,
            repo_id=req.repo_id,
            branches=[_branch_spec(b) for b in req.branches],
            merges=[
                branches.MergeSpec(
                    source=m.source,
                    target=m.target,
                    merge_commit_sha=m.merge_commit_sha,
                    kind=m.kind or branches.MERGE_KIND_MERGE,
                )
                for m in req.merges
            ],
            additive=req.additive,
            unmirrored=list(req.unmirrored),
            deletions_deferred=req.deletions_deferred,
            merge_request_lines_unvouched=req.merge_request_lines_unvouched,
        )
        report = _SweepOverlays()
        if result.refused:
            logger.warning("sync_branches refused: %s", result.refused)
        else:
            await self._maintain_anchors_after_sweep(
                req.project_id, req.repo_id, req.additive,
            )
            await self._drop_overlays_of_vanished(
                req.project_id, req.repo_id, result.vanished,
            )
            # Only the authoritative sweep orders rebuilds. An additive write registers one
            # task's branch and orders nothing, and listing here would stamp every overlay it
            # returned as tried — pushing real work to the back of the queue for a caller that
            # never looks at the list.
            if not req.additive:
                report = await self._stale_overlays_after_sweep(
                    req.project_id, req.repo_id,
                )
        return SyncBranchesResponse(
            branches_upserted=result.branches_upserted,
            edges_written=result.edges_written,
            marked_deleted=result.marked_deleted,
            refused=result.refused,
            stale_overlays=report.overlays,
            overlays_deferred=report.deferred,
            overlays_dormant=report.dormant,
            overlays_inactive=report.inactive,
            branches_unchanged=result.branches_unchanged,
            cycles_after_write=result.cycles_after_write,
            parent_edges_cleared=result.parent_edges_cleared,
            deletions_deferred=result.deletions_deferred,
        )

    async def list_stale_anchors(
        self, list_stale_anchors_request: ListStaleAnchorsRequest,
    ) -> ListStaleAnchorsResponse:
        """Anchors written under an earlier incarnation of a live branch (ADR-167).

        Thin: which of them the branch's current tip still contains is a git question, and the
        caller holds the clone.
        """
        req = list_stale_anchors_request
        try:
            rows = await anchors.stale_anchors(
                self._repo, project_id=req.project_id, repo_id=req.repo_id,
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return ListStaleAnchorsResponse(
            anchors=[
                StaleAnchor(
                    entry_fqn=row.entry_fqn,
                    branch=row.branch,
                    commit_sha=row.commit_sha,
                    anchor_state=row.anchor_state,
                    anchor_incarnation=row.anchor_incarnation,
                    branch_incarnation=row.branch_incarnation,
                    branch_tip_sha=row.branch_tip_sha,
                    provable=row.provable,
                )
                for row in rows
            ],
        )

    async def readmit_anchors(
        self, readmit_anchors_request: ReadmitAnchorsRequest,
    ) -> ReadmitAnchorsResponse:
        """Re-admit the anchors the caller proved are on their branch's current line (ADR-167)."""
        req = readmit_anchors_request
        try:
            result = await anchors.readmit_anchors(
                self._repo,
                project_id=req.project_id,
                repo_id=req.repo_id,
                anchors=[
                    anchors.AnchorReadmission(
                        entry_fqn=a.entry_fqn,
                        branch=a.branch,
                        commit_sha=a.commit_sha,
                        from_incarnation=a.from_incarnation,
                        to_incarnation=a.to_incarnation,
                    )
                    for a in req.anchors
                ],
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return ReadmitAnchorsResponse(
            readmitted=len(result.readmitted),
            changed_since_listed=result.changed_since_listed,
        )

    async def list_unplaced_anchors(
        self, list_unplaced_anchors_request: ListUnplacedAnchorsRequest,
    ) -> ListUnplacedAnchorsResponse:
        """Anchors over a clean tree whose HEAD no observation names, with their line's journal (BR-3.1c).

        Thin: which observation first contains the HEAD is a git question, and the caller holds the clone.
        """
        req = list_unplaced_anchors_request
        try:
            lines = await anchor_points.unplaced_work(self._repo, project_id=req.project_id, repo_id=req.repo_id)
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return ListUnplacedAnchorsResponse(
            lines=[
                UnplacedLine(
                    branch=line.branch,
                    works=[UnplacedWork(over=w.over, entry_fqns=list(w.entries)) for w in line.works],
                    observations=[LineObservation(seq=o.seq, sha=o.sha, move=o.move) for o in line.observations],
                )
                for line in lines
            ],
        )

    async def place_anchors(self, place_anchors_request: PlaceAnchorsRequest) -> PlaceAnchorsResponse:
        """Write the points the caller proved with git (BR-3.1c), compare-and-set."""
        req = place_anchors_request
        placements = [
            anchor_points.AnchorPlacement(
                branch=p.branch, over=p.over, seq=p.seq, sha=p.sha, entries=tuple(p.entry_fqns),
            )
            for p in req.placements
        ]
        try:
            placed = await anchor_points.place_anchors(
                self._repo, project_id=req.project_id, repo_id=req.repo_id, placements=placements,
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        asked = sum(len(p.entries) for p in placements)
        return PlaceAnchorsResponse(placed=placed, changed_since_listed=asked - placed)

    async def list_line_cutoffs(self, list_line_cutoffs_request: ListLineCutoffsRequest) -> ListLineCutoffsResponse:
        """Forks, merges and readers' bases of this repository to ask git about, with their lines' journals (BR-3.2).

        Thin: where a branch left a line is a git question, and the caller holds the clone.
        """
        req = list_line_cutoffs_request
        try:
            unsettled = await line_cutoffs.unsettled_cutoffs(
                self._repo, project_id=req.project_id, repo_id=req.repo_id,
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return ListLineCutoffsResponse(
            journals=[
                LineJournal(
                    line=j.line, tip_seq=j.tip_seq, tip_sha=j.tip_sha,
                    observations=[LineObservation(seq=o.seq, sha=o.sha, move=o.move) for o in j.observations],
                )
                for j in unsettled.journals
            ],
            forks=[
                ForkQuestion(branch=f.branch, branch_tip=f.branch_tip, line=f.line, line_seq=f.line_seq)
                for f in unsettled.forks
            ],
            merges=[
                MergeQuestion(source_fqn=m.source_fqn, target=m.target, work=m.work, target_seq=m.target_seq)
                for m in unsettled.merges
            ],
            bases=[BaseQuestion(line=b.line, sha=b.sha, line_seq=b.line_seq) for b in unsettled.bases],
        )

    async def record_line_cutoffs(
        self, record_line_cutoffs_request: RecordLineCutoffsRequest,
    ) -> RecordLineCutoffsResponse:
        """Write the forks, merge and base observations the caller found with git (BR-3.2), compare-and-set."""
        req = record_line_cutoffs_request
        try:
            recorded = await line_cutoffs.record_cutoffs(
                self._repo, project_id=req.project_id, repo_id=req.repo_id, answers=_cutoff_answers(req),
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return RecordLineCutoffsResponse(
            forks_recorded=recorded.forks, merges_recorded=recorded.merges, bases_recorded=recorded.bases,
            changed_since_listed=recorded.changed_since_listed,
        )

    async def _stale_overlays_after_sweep(
        self, project_id: str, repo_id: str,
    ) -> _SweepOverlays:
        """What to recompute after this sweep, and what was held back.

        The watermark travels because it decides the WORK: an overlay never
        built needs a full pass, one whose branch moved needs the diff since that
        commit, one whose BASE moved needs the diff the base introduced.
        Reporting a bare name would throw away the fact the sweep just computed
        and force the expensive answer on every branch that moved.

        Reported by the sweep because the sweep is what MOVED them: it has just
        written the new tips, so this is the first moment the answer is true.
        Asking separately would race the next sweep.

        Scoped to the repository this call swept. The sweep runs once PER
        REPOSITORY, so a project-wide answer here is repeated once per repository
        and the caller recomputes the same branches twice — seen live on a
        two-repository project, which ordered ten recomputes for five branches
        and reported the budget as 50 deferred instead of 25.

        Bounded by the activity window and the per-sweep budget, and both bounds
        are COUNTED into the answer. A capped list reads as "five branches lag"
        unless the branches it dropped are named somewhere the caller can see.

        Best-effort: the sweep's own product is the branch graph, and failing to
        list what to recompute must not lose it.
        """
        try:
            report = await branches.stale_overlays(
                self._repo,
                project_id,
                repo_id=repo_id,
                active_days=settings.branch_overlay_active_days,
                budget=settings.branch_overlay_max_per_sweep,
            )
        except Exception:
            logger.warning(
                "could not list stale overlays for project %s", project_id,
                exc_info=True,
            )
            return _SweepOverlays()
        # The list is an ORDER: stamp it, so whatever this sweep fails to rebuild waits behind
        # the overlays nobody has tried yet instead of heading the next pass again. Losing the
        # stamp costs fairness for one pass, never the sweep, so it degrades to a log line.
        try:
            await branches.mark_overlays_ordered(self._repo, project_id, report.entries)
        except Exception:
            logger.warning(
                "could not stamp the ordered overlays of project %s; a failed rebuild may "
                "head the next pass's queue again", project_id, exc_info=True,
            )
        return _SweepOverlays(
            overlays=[
                StaleOverlay(
                    repo_id=row["repo_id"],
                    branch=row["name"],
                    computed_from=row["computed_from"],
                    tip=row["tip"],
                    base_computed_from=row["base_computed_from"],
                    base_tip=row["base_tip"],
                    base_branch=row["base_branch"],
                    reason=row["reason"],
                )
                for row in report.entries
            ],
            deferred=report.deferred,
            dormant=report.dormant,
            inactive=report.inactive,
        )

    async def _drop_overlays_of_vanished(
        self, project_id: str, repo_id: str, vanished: list[str],
    ) -> None:
        """Tear down the graph overlay of every branch that is gone (§12).

        Both endings qualify. A branch that was merged has its difference in the
        base graph now; one that was abandoned describes work nobody has. Either
        way the overlay is a picture of a branch that no longer exists, and
        ADR-061 §12 calls it recomputable — there is nothing to preserve.

        An overlay is a synthetic project, so this is the ordinary project-data
        delete. Best-effort per branch: a leftover overlay is invisible to base
        reads (it lives under its own project id), so failing here costs disk,
        not correctness, and must not fail the sweep.
        """
        for name in vanished:
            overlay = overlay_project_id(
                project_id, branch_overlay_key(repo_id, name),
            )
            try:
                await self._repo.delete_project_data(overlay)
            except Exception:
                logger.warning(
                    "could not drop the overlay of vanished branch %s", name,
                    exc_info=True,
                )
            # The "not an issue" marks of the line live in the BASE scope (ADR-162), so
            # the overlay delete above cannot reach them. Independent of it: a failed
            # overlay delete leaves disk behind and must not also leave the marks.
            try:
                await self._repo.query(
                    DROP_MARKS_OF_LINE, pid=project_id, line_scope=overlay,
                )
            except Exception:
                logger.warning(
                    "could not drop the not-an-issue marks of vanished branch %s",
                    name, exc_info=True,
                )

    async def _maintain_anchors_after_sweep(
        self, project_id: str, repo_id: str, additive: bool,
    ) -> None:
        """Three things the sweep has just made possible.

        **Completing deferred anchors** (ADR-061 §2): an entry written while its
        work was uncommitted waits for a commit, and this sweep is how Council
        learns the branch has one. Runs for additive writes too — registering a
        task's branch with a real tip is exactly such a moment.

        **Migrating unanchored entries** (ADR-061 §14) — see below.

        **Settling anchor points** (ADR-233, BR-D1) — ``anchor_points``.

        The cached reachability sets are NOT dropped here: ``sync_branches`` did
        that as part of its own write, like every other write of the branch graph
        (``branches._writing_branch_graph``). A drop here used to be the only one,
        on the belief that a sweep is the only writer — it is not, a write recording
        a branch nobody has pushed is another (ADR-116).
        """
        try:
            completed = await anchors.complete_anchors_for_repo(
                self._repo, project_id=project_id, repo_id=repo_id,
            )
        except Exception:
            logger.exception(
                "completing deferred anchors failed for project %s repo %s "
                "(branch sync stands)", project_id, repo_id,
            )
        else:
            if completed:
                logger.info(
                    "deferred anchors completed: project=%s repo=%s entries=%d",
                    project_id, repo_id, completed,
                )
        await self._migrate_anchors_after_sweep(project_id, additive)
        await self._settle_points_after_sweep(project_id, repo_id)

    async def _settle_points_after_sweep(self, project_id: str, repo_id: str) -> None:
        """Give anchors their point now that the sweep has numbered the lines' tips (ADR-233, BR-D1).

        After the completion on purpose: a completed anchor whose point is settled here takes the point
        as its commit. A failure leaves the points for the next sweep and the sweep stands."""
        try:
            await anchor_points.settle_anchor_points(self._repo, project_id=project_id, repo_id=repo_id)
        except Exception:
            logger.exception(
                "settling anchor points failed for project %s repo %s (branch sync stands)",
                project_id, repo_id,
            )

    async def _migrate_anchors_after_sweep(
        self, project_id: str, additive: bool,
    ) -> None:
        """Bind entries that have no branch yet (ADR-061 §14).

        Triggered here because this is the moment the graph first learns what a
        project's default branch is — and an entry cannot be anchored before
        that. A startup pass would run mostly before any sweep and skip almost
        everything; a separate RPC would need a caller who knows to call it after
        every sweep, which is the same thing with more moving parts.

        Only after an authoritative sweep. An additive write speaks for one
        branch (a task registering the branch it just created) and says nothing
        about the project's shape.

        Idempotent and cheap when there is nothing to do — one query that returns
        no rows. Never fails the sweep: the branch graph is the sweep's job, and
        the migration converges on the next one.
        """
        if additive:
            return
        try:
            outcome = await anchors.migrate_unanchored_to_default(
                self._repo, project_id,
            )
        except Exception:
            logger.exception(
                "anchor migration failed for project %s (branch sync stands)",
                project_id,
            )
            return
        if outcome.entries_anchored or outcome.left_unanchored:
            logger.info(
                "anchor migration after sweep: project=%s anchored=%d left=%d",
                project_id, outcome.entries_anchored,
                len(outcome.left_unanchored),
            )
