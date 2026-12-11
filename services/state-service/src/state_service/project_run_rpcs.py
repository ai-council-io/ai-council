"""Analysis jobs, knowledge-seed runs and branch-sync runs over a project."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import PaginatedResponse, Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob as ProtoJob,
)
from ai_council_proto.ai_council.state.v1 import (
    BranchSyncRun as ProtoBranchSyncRun,
)
from ai_council_proto.ai_council.state.v1 import (
    BranchSyncRunListItem as ProtoBranchSyncRunListItem,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateJobRequest,
    CreateJobResponse,
    GetJobRequest,
    GetJobResponse,
    GetLastBranchSyncRunRequest,
    GetLastBranchSyncRunResponse,
    JobStatus,
    ListBranchSyncRunsRequest,
    ListBranchSyncRunsResponse,
    ListJobsRequest,
    ListJobsResponse,
    ListKnowledgeSeedRunsRequest,
    ListKnowledgeSeedRunsResponse,
    ListNonTerminalJobsRequest,
    ListNonTerminalJobsResponse,
    ListRepositoriesToSeedRequest,
    ListRepositoriesToSeedResponse,
    RecordBranchSyncRunRequest,
    RecordBranchSyncRunResponse,
    RecordKnowledgeSeedRunRequest,
    RecordKnowledgeSeedRunResponse,
    UpdateJobStatusRequest,
    UpdateJobStatusResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    KnowledgeSeedRun as ProtoKnowledgeSeedRun,
)
from ai_council_proto.ai_council.state.v1 import (
    RepositoryToSeed as ProtoRepositoryToSeed,
)
from ai_council_shared.tenant_scope import company_filter

from state_service.models import (
    AnalysisJob,
    AnalysisStatus,
    BranchSyncRun,
    KnowledgeSeedRun,
)
from state_service.wire_time import _dt_from_ts, _ts_or_empty

if TYPE_CHECKING:
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)


# Mapping proto JobStatus -> internal AnalysisStatus
_JOB_STATUS_MAP: dict[int, AnalysisStatus] = {
    JobStatus.PENDING: AnalysisStatus.PENDING,
    JobStatus.RUNNING: AnalysisStatus.ANALYZING,
    JobStatus.COMPLETED: AnalysisStatus.COMPLETED,
    JobStatus.FAILED: AnalysisStatus.FAILED,
    JobStatus.CANCELLED: AnalysisStatus.CANCELLED,
}


_STATUS_REVERSE_MAP: dict[AnalysisStatus, JobStatus] = {
    AnalysisStatus.PENDING: JobStatus.PENDING,
    AnalysisStatus.PARSING: JobStatus.RUNNING,
    AnalysisStatus.ANALYZING: JobStatus.RUNNING,
    AnalysisStatus.STORING: JobStatus.RUNNING,
    AnalysisStatus.COMPLETED: JobStatus.COMPLETED,
    AnalysisStatus.FAILED: JobStatus.FAILED,
    AnalysisStatus.CANCELLED: JobStatus.CANCELLED,
}


def _job_to_proto(j: AnalysisJob) -> ProtoJob:
    started = Timestamp(seconds=int(j.started_at.timestamp())) if j.started_at else Timestamp()
    finished = Timestamp(seconds=int(j.completed_at.timestamp())) if j.completed_at else Timestamp()
    return ProtoJob(
        id=j.id,
        project_id=j.project_id,
        status=_STATUS_REVERSE_MAP.get(j.status, JobStatus.UNSPECIFIED),
        started_at=started,
        finished_at=finished,
        error_message=j.error_message or "",
        progress=float(j.progress_percent or 0) / 100.0,
        current_layer=j.current_layer or "",
        repo_heads_json=json.dumps(j.repo_heads) if j.repo_heads else "",
        notices=[str(n) for n in (j.notices or [])],
        commits_json=json.dumps(j.commits) if j.commits else "",
    )


def _knowledge_seed_run_to_proto(row: KnowledgeSeedRun) -> ProtoKnowledgeSeedRun:
    return ProtoKnowledgeSeedRun(
        id=row.id,
        project_id=row.project_id,
        repository_id=row.repository_id,
        provider=row.provider,
        provider_repo_id=row.provider_repo_id,
        status=row.status,
        captured=row.captured,
        already_captured=row.already_captured,
        failed_units=row.failed_units,
        # Carried as-is, `None` included: the proto field is `optional` for exactly that, and
        # coercing it to `False` here would put "this run covered everything" on the wire for
        # a run that never enumerated anything.
        history_truncated=row.history_truncated,
        reason=row.reason,
        triggered_by=row.triggered_by,
        started_at=_ts_or_empty(row.started_at),
        finished_at=_ts_or_empty(row.finished_at),
    )


def _branch_sync_run_to_proto(row: BranchSyncRun) -> ProtoBranchSyncRun:
    return ProtoBranchSyncRun(
        id=row.id,
        project_id=row.project_id,
        trigger=row.trigger,
        repos_synced=row.repos_synced,
        branches_upserted=row.branches_upserted,
        edges_written=row.edges_written,
        marked_deleted=row.marked_deleted,
        overlays_ordered=row.overlays_ordered,
        overlays_rebuilt=row.overlays_rebuilt,
        nothing_to_sweep=row.nothing_to_sweep,
        overlays_deferred=row.overlays_deferred,
        overlays_dormant=row.overlays_dormant,
        overlays_inactive=row.overlays_inactive,
        branches_pending=row.branches_pending,
        converged=row.converged,
        refused=list(row.refused or []),
        errors=list(row.errors or []),
        started_at=_ts_or_empty(row.started_at),
        finished_at=_ts_or_empty(row.finished_at),
        # `optional` on the wire: None stays None, so a row that never measured these reads
        # "not measured", not zero (ADR-167, migration 067).
        anchors_readmitted=row.anchors_readmitted,
        anchors_undecided=row.anchors_undecided,
        deletions_deferred=row.deletions_deferred,
        content_merges_unchecked=row.content_merges_unchecked,
    )


class ProjectRunRpcs:
    """The analysis-job, knowledge-seed-run and branch-sync-run RPCs."""

    _repo: StateRepository

    async def create_job(
        self, create_job_request: CreateJobRequest
    ) -> CreateJobResponse:
        job = await self._repo.create_job(project_id=create_job_request.project_id)
        return CreateJobResponse(job=_job_to_proto(job))

    async def get_job(self, get_job_request: GetJobRequest) -> GetJobResponse:
        job = await self._repo.get_job(get_job_request.id)
        if job is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Job not found: {get_job_request.id}",
            )
        return GetJobResponse(job=_job_to_proto(job))

    async def update_job_status(
        self, update_job_status_request: UpdateJobStatusRequest
    ) -> UpdateJobStatusResponse:
        req = update_job_status_request
        internal_status = _JOB_STATUS_MAP.get(req.status, AnalysisStatus.PENDING)

        repo_heads: dict | None = None
        if req.repo_heads_json:
            try:
                loaded = json.loads(req.repo_heads_json)
                if isinstance(loaded, dict):
                    repo_heads = loaded
            except ValueError:
                logger.warning("update_job_status: invalid repo_heads_json ignored")
        # ADR-203: sent once, on the run's "parsing" update; absent on every other one, and
        # absent means "leave them". An unreadable value is dropped with a warning rather than
        # failing a progress write over a record nothing decides on.
        commits: dict | None = None
        if req.commits_json:
            try:
                loaded = json.loads(req.commits_json)
            except ValueError:
                loaded = None
            if isinstance(loaded, dict):
                commits = loaded
            else:
                logger.warning("update_job_status: commits_json is not a JSON object — ignored")
        job = await self._repo.update_job_status(
            job_id=req.id,
            status=internal_status,
            current_layer=req.current_layer if req.current_layer else None,
            # Rounded, not truncated: ``progress`` is float32 on the wire, so a reported 0.9
            # arrives as 0.899999976 and ``int()`` stored 89 (the page then read 88).
            progress_percent=round(req.progress * 100) if req.progress is not None else None,
            error_message=req.error_message if req.error_message else None,
            repo_heads=repo_heads,
            # Presence of the wrapper means "replace", an empty one included; absence means
            # "leave them" — the progress updates of a running job never carry it.
            notices=list(req.notices.items) if req.notices is not None else None,
            commits=commits,
        )
        if job is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Job not found: {req.id}",
            )
        return UpdateJobStatusResponse(job=_job_to_proto(job))

    async def list_jobs(
        self, list_jobs_request: ListJobsRequest
    ) -> ListJobsResponse:
        req = list_jobs_request
        page = req.pagination.page if req.pagination else 1
        page_size = req.pagination.page_size if req.pagination else 20
        if page_size <= 0:
            page_size = 20
        offset = (max(page, 1) - 1) * page_size

        jobs = await self._repo.list_jobs(
            project_id=req.project_id,
            offset=offset,
            limit=page_size,
        )
        return ListJobsResponse(
            jobs=[_job_to_proto(j) for j in jobs],
            pagination=PaginatedResponse(
                total=len(jobs),
                page=page,
                page_size=page_size,
            ),
        )

    async def list_non_terminal_jobs(
        self, list_non_terminal_jobs_request: ListNonTerminalJobsRequest
    ) -> ListNonTerminalJobsResponse:
        """Open jobs older than a cutoff — the reconciliation sweep's input.

        A row saying ANALYZING is a claim, not a fact: the workflow that made it
        can die, be terminated, or spin forever on a workflow task it cannot
        decode, and none of those write anything back. The sweep answers the
        question by asking Temporal, and this RPC is how it learns which rows to
        ask about.
        """
        req = list_non_terminal_jobs_request
        # ADR-041 / ADR-065: the caller states its tenant lens before anything
        # else happens. A system sweep spans tenants by saying so
        # (``scope_every_company()``); saying nothing is refused here rather
        # than answered with every tenant's jobs.
        company_id = company_filter(req.scope)
        limit = req.limit or 200
        cutoff = datetime.now(UTC) - timedelta(seconds=req.older_than_seconds)
        jobs = await self._repo.list_non_terminal_jobs(
            company_id=company_id, cutoff=cutoff, limit=limit,
        )
        return ListNonTerminalJobsResponse(jobs=[_job_to_proto(j) for j in jobs])

    #: Retry window applied when the caller does not name one. proto3 cannot tell an unset
    #: int32 from a literal 0, and a zero taken at face value would re-walk every failed
    #: repository on the very next sweep — the hammering this window exists to prevent.
    _DEFAULT_SEED_RETRY_AFTER_HOURS = 24

    async def list_repositories_to_seed(
        self, list_repositories_to_seed_request: ListRepositoriesToSeedRequest,
    ) -> ListRepositoriesToSeedResponse:
        req = list_repositories_to_seed_request
        rows = await self._repo.list_repositories_to_seed(
            retry_after_hours=(
                req.retry_after_hours or self._DEFAULT_SEED_RETRY_AFTER_HOURS
            ),
            project_id=req.project_id,
            include_seeded=req.include_seeded,
        )
        return ListRepositoriesToSeedResponse(
            repositories=[
                ProtoRepositoryToSeed(
                    project_id=repo.project_id,
                    repository_id=repo.id,
                    provider=repo.provider or "",
                    provider_repo_id=repo.provider_repo_id or "",
                    repository_name=repo.name or "",
                    owner_id=owner_id,
                )
                for repo, owner_id in rows
            ],
        )

    async def record_knowledge_seed_run(
        self, record_knowledge_seed_run_request: RecordKnowledgeSeedRunRequest,
    ) -> RecordKnowledgeSeedRunResponse:
        r = record_knowledge_seed_run_request.run
        row = await self._repo.record_knowledge_seed_run(
            project_id=r.project_id,
            repository_id=r.repository_id,
            provider=r.provider,
            provider_repo_id=r.provider_repo_id,
            status=r.status,
            captured=r.captured,
            already_captured=r.already_captured,
            failed_units=r.failed_units,
            history_truncated=r.history_truncated,
            reason=r.reason,
            triggered_by=r.triggered_by,
            started_at=_dt_from_ts(r.started_at),
            finished_at=_dt_from_ts(r.finished_at),
        )
        return RecordKnowledgeSeedRunResponse(run=_knowledge_seed_run_to_proto(row))

    async def list_knowledge_seed_runs(
        self, list_knowledge_seed_runs_request: ListKnowledgeSeedRunsRequest,
    ) -> ListKnowledgeSeedRunsResponse:
        req = list_knowledge_seed_runs_request
        rows = await self._repo.list_knowledge_seed_runs(
            req.project_id, req.limit, req.offset,
        )
        return ListKnowledgeSeedRunsResponse(
            runs=[_knowledge_seed_run_to_proto(r) for r in rows],
        )

    async def record_branch_sync_run(
        self, record_branch_sync_run_request: RecordBranchSyncRunRequest,
    ) -> RecordBranchSyncRunResponse:
        r = record_branch_sync_run_request.run
        row = await self._repo.record_branch_sync_run(
            project_id=r.project_id,
            trigger=r.trigger,
            repos_synced=r.repos_synced,
            branches_upserted=r.branches_upserted,
            edges_written=r.edges_written,
            marked_deleted=r.marked_deleted,
            overlays_ordered=r.overlays_ordered,
            overlays_rebuilt=r.overlays_rebuilt,
            nothing_to_sweep=r.nothing_to_sweep,
            overlays_deferred=r.overlays_deferred,
            overlays_dormant=r.overlays_dormant,
            overlays_inactive=r.overlays_inactive,
            branches_pending=r.branches_pending,
            converged=r.converged,
            refused=list(r.refused),
            errors=list(r.errors),
            started_at=_dt_from_ts(r.started_at),
            finished_at=_dt_from_ts(r.finished_at),
            anchors_readmitted=r.anchors_readmitted,
            anchors_undecided=r.anchors_undecided,
            deletions_deferred=r.deletions_deferred,
            content_merges_unchecked=r.content_merges_unchecked,
        )
        return RecordBranchSyncRunResponse(run=_branch_sync_run_to_proto(row))

    async def get_last_branch_sync_run(
        self, get_last_branch_sync_run_request: GetLastBranchSyncRunRequest,
    ) -> GetLastBranchSyncRunResponse:
        """The project's most recent sweep, with ``found`` saying whether there was one.

        A project that has never been swept and one whose sweep found nothing are different
        facts, and a zeroed row would make them the same — which is the confusion the whole
        set of counters exists to prevent.
        """
        row = await self._repo.get_last_branch_sync_run(
            get_last_branch_sync_run_request.project_id,
        )
        if row is None:
            return GetLastBranchSyncRunResponse(found=False)
        return GetLastBranchSyncRunResponse(
            run=_branch_sync_run_to_proto(row), found=True,
        )

    async def list_branch_sync_runs(
        self, list_branch_sync_runs_request: ListBranchSyncRunsRequest,
    ) -> ListBranchSyncRunsResponse:
        """Every sweep inside the caller's tenant, newest first (audit AF-340).

        The lens is applied HERE and on its own line, before the repository attribute is even
        resolved: Python evaluates arguments after the attribute, so folding the call into the
        argument list would make "refuse before doing anything" accidental rather than
        arranged (ADR-065).

        ``examined`` travels beside ``total`` because a page of no failures and an install
        nobody has swept are the same empty list otherwise.
        """
        req = list_branch_sync_runs_request
        company_id = company_filter(req.scope)
        rows, total, examined = await self._repo.list_branch_sync_runs(
            company_id=company_id,
            project_id=req.project_id,
            only_failed=req.only_failed,
            limit=req.limit,
            offset=req.offset,
        )
        return ListBranchSyncRunsResponse(
            items=[
                ProtoBranchSyncRunListItem(
                    run=_branch_sync_run_to_proto(row), project_name=name,
                )
                for row, name in rows
            ],
            total=total,
            examined=examined,
        )
