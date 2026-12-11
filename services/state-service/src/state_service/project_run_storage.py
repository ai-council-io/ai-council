"""The runs over a project: analysis jobs, knowledge-seed runs and branch-sync runs."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, case, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    AnalysisJob,
    AnalysisStatus,
    BranchSyncRun,
    KnowledgeSeedRun,
    Project,
    Repository,
)
from state_service.row_company import _company_of_project

if TYPE_CHECKING:
    from sqlalchemy import Select

logger = logging.getLogger(__name__)


class ProjectRunStorage:
    """The ``analysis_jobs``, ``knowledge_seed_run`` and ``branch_sync_run`` rows."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def create_job(self, *, project_id: str, **fields: Any) -> AnalysisJob:  # noqa: ANN401 — passthrough to SQLAlchemy model fields
        """Create an analysis job.

        The job's company is its project's company at this moment, read here — a caller
        cannot supply one (``company_id`` in ``fields`` is a TypeError, not a quiet override).

        Args:
            project_id: the project the job analyses.
            **fields: other job fields (commit_sha, layers_config, etc.)

        Returns:
            Created AnalysisJob object
        """
        async with self._session_factory() as session:
            job = AnalysisJob(
                project_id=project_id,
                company_id=await _company_of_project(session, project_id),
                **fields,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            logger.info("Job created: id=%s, project=%s", job.id, job.project_id)
            return job

    async def get_job(self, job_id: str) -> AnalysisJob | None:
        """Get an analysis job by ID."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(AnalysisJob).where(AnalysisJob.id == job_id)
            )
            return result.scalar_one_or_none()

    async def list_jobs(
        self,
        project_id: str,
        offset: int = 0,
        limit: int = 20,
    ) -> Sequence[AnalysisJob]:
        """Get a list of jobs for a project."""
        async with self._session_factory() as session:
            stmt = (
                select(AnalysisJob)
                .where(AnalysisJob.project_id == project_id)
                .order_by(AnalysisJob.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
            result = await session.execute(stmt)
            return result.scalars().all()

    #: Statuses a job can still leave on its own. Everything else is an outcome
    #: somebody already recorded, and must never be overwritten.
    _OPEN_JOB_STATUSES = (
        AnalysisStatus.PENDING,
        AnalysisStatus.PARSING,
        AnalysisStatus.ANALYZING,
        AnalysisStatus.STORING,
    )

    async def list_non_terminal_jobs(
        self,
        company_id: str | None,
        cutoff: datetime,
        limit: int = 200,
    ) -> Sequence[AnalysisJob]:
        """Open jobs whose run began before ``cutoff``, oldest first.

        The input to reconciliation: a row that still claims to be running is
        either genuinely running or was abandoned by a workflow that died
        without saying so, and only Temporal can tell the two apart. This
        answers "which rows are worth asking about".

        ``started_at`` is NULL until the first active transition, so the age is
        read from ``coalesce(started_at, created_at)`` — a job that never
        started is exactly the case that needs a cutoff most (it may have been
        queued behind a lost queue workflow).

        ``company_id=None`` means no WHERE clause, and is reachable only through
        an explicit ``all_companies`` scope at the servicer (ADR-065).
        """
        age_column = func.coalesce(AnalysisJob.started_at, AnalysisJob.created_at)
        async with self._session_factory() as session:
            stmt = (
                select(AnalysisJob)
                .where(AnalysisJob.status.in_(self._OPEN_JOB_STATUSES))
                .where(age_column < cutoff)
                .order_by(age_column.asc())
                .limit(limit)
            )
            if company_id is not None:
                stmt = stmt.where(AnalysisJob.company_id == company_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def update_job_status(
        self,
        job_id: str,
        status: AnalysisStatus,
        current_layer: str | None = None,
        progress_percent: int | None = None,
        error_message: str | None = None,
        repo_heads: dict | None = None,
        notices: list[str] | None = None,
        commits: dict | None = None,
    ) -> AnalysisJob | None:
        """Update the status of an analysis job.

        Args:
            job_id: job UUID
            status: new status
            current_layer: current analysis layer
            progress_percent: completion percentage
            error_message: error message (for FAILED status)
            repo_heads: per-repo analysed heads, stamped on the final update
            notices: REPLACES the job's notices when given, including with an empty list;
                ``None`` leaves them as they are
            commits: the commit each repository stood on as the run started (ADR-203), written
                once; ``None`` — every other update — leaves them as they are

        Returns:
            Updated job or None
        """
        values: dict[str, Any] = {"status": status}
        if current_layer is not None:
            values["current_layer"] = current_layer
        if progress_percent is not None:
            values["progress_percent"] = progress_percent
        if error_message is not None:
            values["error_message"] = error_message
        if repo_heads is not None:
            # ADR-046 (M3.2): per-repo analysed-heads snapshot, stamped on
            # the final COMPLETED update.
            values["repo_heads"] = repo_heads
        if notices is not None:
            values["notices"] = notices
        if commits is not None:
            values["commits"] = commits

        # Set timestamps based on status
        now = datetime.now(UTC)
        active_statuses = (AnalysisStatus.PARSING, AnalysisStatus.ANALYZING, AnalysisStatus.STORING)
        if status in active_statuses:
            # Set started_at only if not already set (first active transition)
            values["started_at"] = case(
                (AnalysisJob.started_at.is_(None), now),
                else_=AnalysisJob.started_at,
            )
        if status in (AnalysisStatus.COMPLETED, AnalysisStatus.FAILED, AnalysisStatus.CANCELLED):
            values["completed_at"] = now
            # A finished run has no current stage. A run that STOPPED keeps the one it stopped at:
            # it is the only record of where, and the analysis page names it ("It stopped while
            # …"). Clearing it on every terminal status left all 361 failed rows of the local
            # stand without one (2026-09-30).
            if status == AnalysisStatus.COMPLETED and "current_layer" not in values:
                values["current_layer"] = ""

        async with self._session_factory() as session:
            await session.execute(
                update(AnalysisJob).where(AnalysisJob.id == job_id).values(**values)
            )
            await session.commit()
            result = await session.execute(
                select(AnalysisJob).where(AnalysisJob.id == job_id)
            )
            return result.scalar_one_or_none()

    async def cancel_job(self, job_id: str) -> AnalysisJob | None:
        """Cancel an analysis job."""
        return await self.update_job_status(
            job_id=job_id,
            status=AnalysisStatus.CANCELLED,
        )

    async def list_repositories_to_seed(
        self,
        *,
        retry_after_hours: int,
        project_id: str = "",
        include_seeded: bool = False,
    ) -> list[tuple[Repository, str]]:
        """Repositories that still owe a knowledge seed, with their project's owner.

        The eligibility is computed HERE, as a join, rather than by a caller holding a list
        of "projects to seed". A project acquires forge repositories by three different
        routes today and will acquire more; anything that has to be remembered at each of
        them is a trap, and the sweep exists precisely so nobody has to remember.

        Two conditions, and they answer different questions:

        * **no successful run** — the seed has never covered this repository. Success is
          per-repository, not per-project: adding a second repository to a seeded project
          must bring the new one in without re-walking the old one.
        * **no attempt inside the retry window** — a forge that is down stays down, and
          re-walking it every fire helps nobody. Without this a permanently unreachable
          repository would spend the sweep's budget forever.

        ``include_seeded`` drops both, and only the explicit re-run passes it: seeding is
        idempotent by construction (one unit of work holds at most one draft slot), so a
        human who asks again must not be answered "already done".

        **There is deliberately no filter on ``provider``.** Until the history could only be
        read as merge requests, this clause carried
        ``provider IN ('gitlab','github') AND provider_repo_id <> ''`` — a capability check
        wearing a policy's clothes. Since the seed can also read a repository's COMMITS from
        the clone the analysis already keeps, the column answers nothing about walkability:
        the canonical layout resolver takes every provider alike, and what makes a row
        unwalkable is a missing clone, which ``provider`` cannot show. Keeping the clause
        would have put the test on an axis that no longer separates the cases.

        The orchestrator's ``history_lister_for`` is the other half, and admitting everything
        is what lets the two halves agree BY CONSTRUCTION rather than by two lists staying in
        step: there is no complement left to disagree about. The remaining error is one-sided
        and chosen — a row whose clone is missing fails, names its reason in the journal and
        is retried after the window, which is loud and bounded; a row withheld here would
        never be seeded and nothing anywhere would say so.

        Rows whose project has no owner are RETURNED, with an empty owner. Filtering them
        away would leave an operator with a project that silently never seeds and nothing
        anywhere saying why.
        """
        cutoff = datetime.now(UTC) - timedelta(hours=max(retry_after_hours, 0))
        async with self._session_factory() as session:
            # The owner is coalesced in PYTHON, not in SQL: `projects.owner_id` is a uuid
            # column and Postgres refuses `COALESCE(uuid, '')` outright
            # (DatatypeMismatchError). Casting to text to satisfy it would push a database
            # into inventing an empty identity, which is the caller's judgement to make.
            stmt = (
                select(Repository, Project.owner_id)
                .join(Project, Project.id == Repository.project_id)
                .order_by(Repository.created_at)
            )
            if project_id:
                stmt = stmt.where(Repository.project_id == project_id)
            if not include_seeded:
                succeeded = exists().where(
                    and_(
                        KnowledgeSeedRun.repository_id == Repository.id,
                        KnowledgeSeedRun.status == "succeeded",
                    ),
                )
                attempted_recently = exists().where(
                    and_(
                        KnowledgeSeedRun.repository_id == Repository.id,
                        KnowledgeSeedRun.started_at >= cutoff,
                    ),
                )
                stmt = stmt.where(~succeeded, ~attempted_recently)
            result = await session.execute(stmt)
            # `or ""` here rather than in SQL: a legacy row with no owner reads as "no forge
            # identity", which the caller reports to an operator, instead of reaching the
            # workflow as ``None`` and failing on an attribute nobody expected to be absent.
            return [(row[0], row[1] or "") for row in result.all()]

    async def record_knowledge_seed_run(
        self,
        *,
        project_id: str,
        repository_id: str,
        provider: str,
        provider_repo_id: str,
        status: str,
        captured: int,
        already_captured: int,
        failed_units: int,
        history_truncated: bool | None,
        reason: str,
        triggered_by: str,
        started_at: datetime | None,
        finished_at: datetime | None,
    ) -> KnowledgeSeedRun:
        """Append one seed-journal row and return it."""
        row = KnowledgeSeedRun(
            project_id=project_id,
            repository_id=repository_id,
            provider=provider,
            provider_repo_id=provider_repo_id,
            status=status,
            captured=captured,
            already_captured=already_captured,
            failed_units=failed_units,
            history_truncated=history_truncated,
            reason=reason,
            triggered_by=triggered_by or "sweep",
            finished_at=finished_at,
        )
        if started_at is not None:
            row.started_at = started_at
        async with self._session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def list_knowledge_seed_runs(
        self, project_id: str, limit: int, offset: int,
    ) -> list[KnowledgeSeedRun]:
        """Seed journal for a project, newest first."""
        async with self._session_factory() as session:
            stmt = (
                select(KnowledgeSeedRun)
                .where(KnowledgeSeedRun.project_id == project_id)
                .order_by(KnowledgeSeedRun.started_at.desc())
                .offset(offset)
            )
            if limit > 0:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def record_branch_sync_run(
        self,
        *,
        project_id: str,
        trigger: str,
        repos_synced: int,
        branches_upserted: int,
        edges_written: int,
        marked_deleted: int,
        overlays_ordered: int,
        overlays_rebuilt: int,
        nothing_to_sweep: bool,
        overlays_deferred: int,
        overlays_dormant: int,
        overlays_inactive: int,
        branches_pending: int,
        converged: bool,
        refused: list[str],
        errors: list[str],
        started_at: datetime | None,
        finished_at: datetime | None,
        anchors_readmitted: int | None = None,
        anchors_undecided: int | None = None,
        deletions_deferred: int | None = None,
        content_merges_unchecked: int | None = None,
    ) -> BranchSyncRun:
        """Append one branch-sweep journal row and return it.

        The three ADR-167 counters stay ``None`` unless the pass measured them — see the model.
        """
        row = BranchSyncRun(
            project_id=project_id,
            trigger=trigger,
            repos_synced=repos_synced,
            branches_upserted=branches_upserted,
            edges_written=edges_written,
            marked_deleted=marked_deleted,
            overlays_ordered=overlays_ordered,
            overlays_rebuilt=overlays_rebuilt,
            nothing_to_sweep=nothing_to_sweep,
            overlays_deferred=overlays_deferred,
            overlays_dormant=overlays_dormant,
            overlays_inactive=overlays_inactive,
            branches_pending=branches_pending,
            converged=converged,
            refused=refused,
            errors=errors,
            anchors_readmitted=anchors_readmitted,
            anchors_undecided=anchors_undecided,
            deletions_deferred=deletions_deferred,
            content_merges_unchecked=content_merges_unchecked,
        )
        if started_at is not None:
            row.started_at = started_at
        if finished_at is not None:
            row.finished_at = finished_at
        async with self._session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return row

    async def get_last_branch_sync_run(self, project_id: str) -> BranchSyncRun | None:
        """The project's most recent sweep, or ``None`` if it has never been swept.

        ``None`` and "a sweep that found nothing" are different answers, and the screen has to
        be able to tell them apart — hence a nullable row rather than a zeroed one.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(BranchSyncRun)
                .where(BranchSyncRun.project_id == project_id)
                .order_by(BranchSyncRun.started_at.desc())
                .limit(1),
            )
            return result.scalars().first()

    async def list_branch_sync_runs(
        self,
        *,
        company_id: str | None,
        project_id: str,
        only_failed: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[BranchSyncRun, str]], int, int]:
        """The sweep journal across projects, newest first, each row with its project name.

        ``get_last_branch_sync_run`` answers "how fresh is THIS project". Nobody could ask
        "which passes failed" — the only place that had an answer was a container log, which
        the admin-observability convention does not accept as a surface (audit AF-340).

        Returns ``(rows, total, examined)``.

        ``examined`` is the same population with ``only_failed`` LIFTED, and it is not
        decoration: a page showing no failures and a project nobody has ever swept produce
        the same empty list, and only a denominator tells them apart. Both counts come out of
        ONE statement so they describe one snapshot — read separately they can disagree the
        moment a sweep lands between them, and a disagreement is indistinguishable from a bug.

        ``nothing_to_sweep`` is deliberately NOT a failure here: it is a fact about the
        project, and folding it in would refill the list with the 196-of-200 false alarms
        AF-255 took out of ``errors``. A REFUSAL is: the graph declined the write, so the
        repository's branches are not in the graph, and an operator triaging failures needs
        that row.
        """
        # "Did this pass fail" is ONE question, and it is answered here so the screen and
        # this filter cannot answer it differently. `refused` counts: the graph declined to
        # write a repository, so that repository's branches did not land — measured live on
        # 2026-08-27, where two passes carried a refusal and no error, showed as failing on
        # the journal screen, and vanished under its own "failing only" filter.
        failed = (
            func.jsonb_array_length(BranchSyncRun.errors) > 0
        ) | (
            func.jsonb_array_length(BranchSyncRun.refused) > 0
        )

        def _scoped(stmt: Select[Any]) -> Select[Any]:
            stmt = stmt.join(Project, Project.id == BranchSyncRun.project_id)
            if company_id is not None:
                stmt = stmt.where(Project.company_id == company_id)
            if project_id:
                stmt = stmt.where(BranchSyncRun.project_id == project_id)
            return stmt

        async with self._session_factory() as session:
            counts = await session.execute(
                _scoped(
                    select(
                        func.count().label("examined"),
                        func.count().filter(failed).label("failed"),
                    ).select_from(BranchSyncRun),
                ),
            )
            examined, failed_count = counts.one()
            total = failed_count if only_failed else examined

            page = _scoped(select(BranchSyncRun, Project.name))
            if only_failed:
                page = page.where(failed)
            page = page.order_by(BranchSyncRun.started_at.desc()).offset(offset)
            if limit > 0:
                page = page.limit(limit)
            rows = await session.execute(page)
            return (
                [(row[0], row[1]) for row in rows.all()],
                int(total),
                int(examined),
            )
