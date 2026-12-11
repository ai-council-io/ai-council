from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import grpclib
from ai_council_proto.ai_council.graph.v1 import (
    DescribeProjectScopeRequest,
    GraphServiceStub,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AbandonTaskRequest,
    AbandonTaskResponse,
    AnswerPermissionRequest,
    AnswerPermissionResponse,
    AnswerQuestionRequest,
    AnswerQuestionResponse,
    CancelAnalysisRequest,
    CancelAnalysisResponse,
    CancelTurnRequest,
    CancelTurnResponse,
    DeliveryOutcome,
    GetProgressRequest,
    GetProgressResponse,
    OrchestratorServiceBase,
    SignalMrCreatedRequest,
    SignalMrCreatedResponse,
    StartAnalysisRequest,
    StartAnalysisResponse,
    StartTaskLifecycleRequest,
    StartTaskLifecycleResponse,
    SubmitUserPromptRequest,
    SubmitUserPromptResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    GetTaskAnalysisStatusRequest as ProtoGetTaskAnalysisStatusRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    GetTaskAnalysisStatusResponse as ProtoGetTaskAnalysisStatusResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    PurgeOrphanScopeRequest as ProtoPurgeOrphanScopeRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    PurgeOrphanScopeResponse as ProtoPurgeOrphanScopeResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    PurgeProjectRequest as ProtoPurgeProjectRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    PurgeProjectResponse as ProtoPurgeProjectResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    ResolveReviewBasesRequest as ProtoResolveReviewBasesRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    ResolveReviewBasesResponse as ProtoResolveReviewBasesResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SeedProjectKnowledgeRequest as ProtoSeedProjectKnowledgeRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SeedProjectKnowledgeResponse as ProtoSeedProjectKnowledgeResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartDevServerRequest as ProtoStartDevServerRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartDevServerResponse as ProtoStartDevServerResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartTaskAnalysisRequest as ProtoStartTaskAnalysisRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartTaskAnalysisResponse as ProtoStartTaskAnalysisResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StopDevServerRequest as ProtoStopDevServerRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StopDevServerResponse as ProtoStopDevServerResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SuggestBranchNameRequest as ProtoSuggestBranchNameRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SuggestBranchNameResponse as ProtoSuggestBranchNameResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SyncProjectBranchesRequest as ProtoSyncProjectBranchesRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SyncProjectBranchesResponse as ProtoSyncProjectBranchesResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    UpdateToolkitRequest as ProtoUpdateToolkitRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    UpdateToolkitResponse as ProtoUpdateToolkitResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateJobRequest,
    GetDevServerRequest,
    GetJobRequest,
    GetProjectRequest,
    GetTaskRequest,
    JobStatus,
    SetProjectPurgeErrorRequest,
    SetProjectPurgeRequest,
    StateServiceStub,
    UpdateJobStatusRequest,
    UpdateTaskRequest,
)
from ai_council_shared.agent_budgets import SUGGEST_BRANCH_NAME_BUDGET_SECONDS
from ai_council_shared.dev_server_state import (
    NOT_REGISTERED as DEV_SERVER_NOT_REGISTERED,
)
from ai_council_shared.dev_server_state import (
    START_IDEMPOTENT_RETRY_STATUSES,
    START_NO_OP_STATUSES,
    START_PROCEED_STATUSES,
    STOP_NO_OP_STATUSES,
    STOP_PROCEED_STATUSES,
    STOP_REJECT_STATUSES,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.review_material import resolve_bases_wait_seconds
from temporalio.client import (
    Client,
    WorkflowExecutionStatus,
    WorkflowFailureError,
)
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from orchestrator_service.activities.branch_sync_runs import TRIGGER_MANUAL
from orchestrator_service.activities.project_purge import (
    PURGE_CLEAR,
    PURGE_DELETE,
    VERDICT_PURGEABLE,
    judge_orphan,
    project_purge_workflow_id,
)
from orchestrator_service.activities.prompt_dispatch import (
    build_answer_permission_rpc_request,
    build_answer_question_rpc_request,
    build_cancel_turn_rpc_request,
)
from orchestrator_service.activities.seed_runs import list_repositories_to_seed
from orchestrator_service.agent_control import (
    AgentStubFactory,
    ControlOutcome,
    dispatch_control_op,
    is_terminal_task_status,
    task_gone,
)
from orchestrator_service.analysis_request import (
    AnalysisQueueInput,
    AnalysisRequestSpec,
    analysis_child_workflow_id,
    queue_workflow_id,
)
from orchestrator_service.config import settings
from orchestrator_service.failure_messages import activity_reason, human_reason
from orchestrator_service.precommit_config import resolve_precommit_command
from orchestrator_service.rpc_mixins import DefectFixRpcs, HostCheckRpcs
from orchestrator_service.task_ids import task_workflow_id
from orchestrator_service.temporal_errors import (
    is_workflow_not_found as _is_workflow_not_found,
)
from orchestrator_service.verdict_wait import await_verdict
from orchestrator_service.workflow_ids import branch_sync_workflow_id, seed_workflow_id
from orchestrator_service.workflows.analysis_queue import AnalysisQueueWorkflow
from orchestrator_service.workflows.dev_server_lifecycle import (
    StartDevServerWorkflow,
    StartDevServerWorkflowInput,
    StopDevServerWorkflow,
    StopDevServerWorkflowInput,
)
from orchestrator_service.workflows.project_purge import (
    OrphanPurgeInput,
    OrphanPurgeWorkflow,
    ProjectPurgeInput,
    ProjectPurgeWorkflow,
    orphan_purge_workflow_id,
)
from orchestrator_service.workflows.resolve_review_bases import (
    ResolveReviewBasesInput,
    ResolveReviewBasesWorkflow,
)
from orchestrator_service.workflows.seed_project_knowledge import (
    SeedProjectKnowledgeInput,
    SeedProjectKnowledgeWorkflow,
)
from orchestrator_service.workflows.suggest_branch_name import (
    SuggestBranchNameInput,
    SuggestBranchNameWorkflow,
)
from orchestrator_service.workflows.sync_branches import (
    SyncBranchesInput,
    SyncBranchesWorkflow,
)
from orchestrator_service.workflows.task_analysis import (
    TaskAnalysisInput,
    TaskAnalysisWorkflow,
)
from orchestrator_service.workflows.task_lifecycle import (
    TaskLifecycleInput,
    TaskLifecycleWorkflow,
    TaskRepoSpec,
)
from orchestrator_service.workflows.update_toolkit import (
    UpdateToolkitWorkflow,
    UpdateToolkitWorkflowInput,
)

logger = logging.getLogger(__name__)

# Map proto JobStatus enum to string representation
_STATUS_NAMES = {
    JobStatus.PENDING: "pending",
    JobStatus.RUNNING: "running",
    JobStatus.COMPLETED: "completed",
    JobStatus.FAILED: "failed",
    JobStatus.CANCELLED: "cancelled",
}

# A job in one of these states has nothing left to cancel, and overwriting it
# would destroy the outcome (``update_job_status`` has no transition guard).
_TERMINAL_JOB_STATUSES = frozenset({
    JobStatus.COMPLETED,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
})

# Temporal execution status → the UI-facing task-analysis status string
# (T14.3/KI-13). RUNNING + CONTINUED_AS_NEW are the only non-terminal
# states; every terminal state other than COMPLETED is surfaced as
# ``failed`` so the quality tab stops spinning. An unmapped (future) status
# defaults to ``failed`` — stopping the spinner is the safe failure mode
# (re-run is always available); spinning forever is the bug we're fixing.
_TASK_ANALYSIS_STATUS_MAP: dict[WorkflowExecutionStatus, str] = {
    WorkflowExecutionStatus.RUNNING: "running",
    WorkflowExecutionStatus.CONTINUED_AS_NEW: "running",
    WorkflowExecutionStatus.COMPLETED: "completed",
    WorkflowExecutionStatus.FAILED: "failed",
    WorkflowExecutionStatus.CANCELED: "failed",
    WorkflowExecutionStatus.TERMINATED: "failed",
    WorkflowExecutionStatus.TIMED_OUT: "failed",
}

#: How long ``SyncProjectBranches`` waits before answering "still running"
#: (ADR-061 B1.5.b). Chosen to cover a normal project comfortably — the sweep
#: reads refs, it does not fetch — while staying under the api-gateway's own
#: generic 120s deadline so a caller that sends no budget still gets a real
#: answer rather than a transport timeout.
_DEFAULT_BRANCH_SYNC_BUDGET_S = 60.0

#: How long ``SuggestBranchName`` waits for the one-shot LLM before answering
#: with an error, when the caller sends no budget of its own. Derived from the
#: op's shared budget (``ai_council_shared.agent_budgets``) so this fallback and
#: the api-gateway's request can never disagree about what the op is allowed.
_DEFAULT_SUGGEST_BRANCH_BUDGET_S = float(SUGGEST_BRANCH_NAME_BUDGET_SECONDS)


async def _record_purge_error(project_id: str, reason: str) -> None:
    """Write why a purge stopped on its project — best effort: the caller raises either way."""
    state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await state_stub.set_project_purge_error(
            SetProjectPurgeErrorRequest(project_id=project_id, error=reason),
        )
    except Exception:  # noqa: BLE001 — the original failure is the one to report
        logger.warning("Could not write the purge failure on project %s", project_id, exc_info=True)
    finally:
        await close_channel_safely(channel)


async def _refuse_while_purging(state_stub: StateServiceStub, project_id: str) -> None:
    """Refuse an analysis of a project a purge holds (ADR-180); let any other answer through.

    A failed CLEAR does not hold the project — its data is only partly cleared, and an analysis
    rebuilds it. A deletion holds it failed or not: its data is going, and its retry resumes.
    An unreadable project is not refused here: this read guards against wasted work, and the
    job's own path already reports a project that does not exist.
    """
    try:
        project = (await state_stub.get_project(GetProjectRequest(id=project_id))).project
    except Exception:  # noqa: BLE001 — see the docstring: the guard degrades, the analysis decides
        logger.warning(
            "Could not read project %s before queueing its analysis", project_id, exc_info=True,
        )
        return
    purge = project.purge
    if purge.kind == PURGE_DELETE or (purge.kind == PURGE_CLEAR and not purge.error):
        doing = "deleted" if purge.kind == PURGE_DELETE else "cleared"
        raise grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            f"the project is being {doing}; an analysis can start once that has finished",
        )


async def _require_project_gone(project_id: str) -> None:
    """NOT_FOUND by id, or a refusal: absence is proven, never read off a listing."""
    state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await state_stub.get_project(GetProjectRequest(id=project_id))
    except grpclib.GRPCError as exc:
        if exc.status == grpclib.const.Status.NOT_FOUND:
            return
        raise grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE,
            f"state-service did not confirm that project {project_id} is gone "
            f"({exc.message}); nothing was purged",
        ) from exc
    finally:
        await close_channel_safely(channel)
    raise grpclib.GRPCError(
        grpclib.const.Status.FAILED_PRECONDITION,
        f"project {project_id} exists — delete it from its page, which archives its knowledge first",
    )


async def _describe_scope(project_id: str) -> Any:  # noqa: ANN401 — DescribeProjectScopeResponse
    graph_stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        return await graph_stub.describe_project_scope(
            DescribeProjectScopeRequest(project_id=project_id),
        )
    finally:
        await close_channel_safely(channel)


class OrchestratorServiceImpl(HostCheckRpcs, DefectFixRpcs, OrchestratorServiceBase):
    """gRPC implementation of OrchestratorService (betterproto/grpclib)."""

    def __init__(
        self,
        temporal_client: Client,
        *,
        agent_stub_factory: AgentStubFactory | None = None,
    ) -> None:
        self._client = temporal_client
        # Injection seam for the control-frame road (answer / cancel), which
        # dispatches to agent-gateway directly rather than through Temporal.
        # ``None`` means "open a one-shot channel per call", which is what
        # production does; tests hand in a double so the verdict the AGENT
        # returns can actually be exercised — the absence of that seam is why
        # every existing test asserted ``delivered=True`` and the false branch
        # went unwritten.
        self._agent_stub_factory = agent_stub_factory

    async def start_analysis(
        self, start_analysis_request: StartAnalysisRequest
    ) -> StartAnalysisResponse:
        """Enqueue an analysis into the project's queue (ADR-052).

        Deliberately does NOT read the project row. The repository set and the
        forge identity are resolved by ``resolve_analyze_input`` when the queue
        actually starts the analysis, so a request that waits behind others
        still analyses the project as it exists then. Snapshotting here is what
        let a stale 13-repo run delete 13 newer repositories on 2026-07-09.

        The job row is created immediately and stays ``PENDING`` — that is the
        "queued" state the UI already renders.

        It reads ONE thing about the project: whether a deletion or a clear holds it (ADR-180).
        That is not a snapshot of the repositories — it is whether the analysis may start at
        all, and an analysis started under a purge writes data the purge is deleting.
        """
        req = start_analysis_request

        state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            await _refuse_while_purging(state_stub, req.project_id)
            try:
                job_resp = await state_stub.create_job(
                    CreateJobRequest(project_id=req.project_id)
                )
                job_id = job_resp.job.id
            except Exception:
                logger.warning(
                    "Could not create job in state-service, using local UUID"
                )
                job_id = str(uuid4())
        finally:
            await close_channel_safely(channel)

        # Unique key: user-initiated runs (manual, MCP, hooks, and the repo
        # add/remove auto-trigger) must NEVER collapse into one another. Only
        # the sweeps pass a stable key to dedup a re-fire of the same trigger.
        spec = AnalysisRequestSpec(
            project_id=req.project_id,
            job_id=job_id,
            request_key=job_id,
            layers=list(req.layers) if req.layers else None,
            changed_files=list(req.changed_files) if req.changed_files else None,
            requester_user_id=req.user_id,
        )

        await self._client.start_workflow(
            AnalysisQueueWorkflow.run,
            AnalysisQueueInput(project_id=req.project_id),
            id=queue_workflow_id(req.project_id),
            task_queue=settings.task_queue,
            start_signal="enqueue",
            start_signal_args=[spec],
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )

        # The analysis runs as a child with this deterministic id; cancellation
        # rebuilds it from the job row, so no in-memory map is needed.
        workflow_id = analysis_child_workflow_id(req.project_id, job_id)
        logger.info(
            "Queued analysis: project=%s, job=%s, workflow=%s",
            req.project_id, job_id, workflow_id,
        )

        return StartAnalysisResponse(
            job_id=job_id,
            workflow_id=workflow_id,
        )

    async def get_progress(
        self, get_progress_request: GetProgressRequest
    ) -> GetProgressResponse:
        """Get analysis progress from state-service."""
        job_id = get_progress_request.job_id

        state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            try:
                job_resp = await state_stub.get_job(GetJobRequest(id=job_id))
                job = job_resp.job
                status = _STATUS_NAMES.get(job.status, "unknown")
                return GetProgressResponse(
                    job_id=job_id,
                    status=status,
                    overall_progress=job.progress,
                    layers=[],
                )
            except Exception:
                logger.warning("Could not fetch job %s from state-service", job_id)
                return GetProgressResponse(
                    job_id=job_id,
                    status="unknown",
                    overall_progress=0.0,
                    layers=[],
                )
        finally:
            await close_channel_safely(channel)

    async def cancel_analysis(
        self, cancel_analysis_request: CancelAnalysisRequest
    ) -> CancelAnalysisResponse:
        """Cancel a queued or running analysis (ADR-052).

        Both targets are addressed, and both are best-effort:

        * the project's queue is signalled, which drops the request if it has
          not started yet (previously impossible — a queued run had no handle);
        * the analysis child workflow is cancelled by its deterministic id.

        The ids come from the job ROW, not from process memory, so cancellation
        keeps working across an orchestrator restart.

        An already-terminal job is left alone: ``update_job_status`` has no
        terminal-transition guard, so stamping CANCELLED over a COMPLETED run
        would erase its real outcome.
        """
        job_id = cancel_analysis_request.job_id

        state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            try:
                job_resp = await state_stub.get_job(GetJobRequest(id=job_id))
                project_id = job_resp.job.project_id
                job_status = job_resp.job.status
            except Exception:
                logger.warning("Could not read job %s — cannot cancel", job_id)
                return CancelAnalysisResponse(cancelled=False)

            if not project_id:
                logger.warning("Job %s has no project — cannot cancel", job_id)
                return CancelAnalysisResponse(cancelled=False)

            if job_status in _TERMINAL_JOB_STATUSES:
                logger.info(
                    "Job %s is already %s — nothing to cancel",
                    job_id, _STATUS_NAMES.get(job_status, "terminal"),
                )
                return CancelAnalysisResponse(cancelled=False)

            logger.info("Cancelling analysis: job=%s, project=%s", job_id, project_id)

            # Either step reaching its target is a successful cancellation; a
            # missing workflow simply means the other step owns this job.
            reached = False

            # 1. Drop it from the queue if it is still waiting.
            try:
                queue = self._client.get_workflow_handle(queue_workflow_id(project_id))
                await queue.signal("cancel_request", job_id)
                reached = True
            except Exception as exc:  # noqa: BLE001 — no live queue is normal
                if not _is_workflow_not_found(exc):
                    logger.warning(
                        "Could not signal analysis queue for project %s: %r",
                        project_id, exc,
                    )

            # 2. Cancel the analysis itself if it is already running.
            try:
                child = self._client.get_workflow_handle(
                    analysis_child_workflow_id(project_id, job_id),
                )
                await child.cancel()
                reached = True
            except Exception as exc:  # noqa: BLE001 — not started yet is normal
                if not _is_workflow_not_found(exc):
                    logger.warning(
                        "Could not cancel analysis workflow for job %s: %r",
                        job_id, exc,
                    )

            if not reached:
                # Both targets were unreachable for a reason other than "gone".
                # Reporting success here would tell the user the analysis stopped
                # while it keeps running.
                return CancelAnalysisResponse(cancelled=False)

            try:
                await state_stub.update_job_status(
                    UpdateJobStatusRequest(
                        id=job_id,
                        status=JobStatus.CANCELLED,
                    )
                )
            except Exception:
                logger.warning("Could not update job %s status to CANCELLED", job_id)
        finally:
            await close_channel_safely(channel)

        return CancelAnalysisResponse(cancelled=True)

    # ------------------------------------------------------------------
    # Task lifecycle (T4.7.a, ADR-025)
    # ------------------------------------------------------------------

    async def start_task_lifecycle(
        self,
        start_task_lifecycle_request: StartTaskLifecycleRequest,
    ) -> StartTaskLifecycleResponse:
        """Start ``TaskLifecycleWorkflow`` for a pre-existing ``task`` row.

        ``workflow_id`` is deterministic so a duplicate REST request
        (api-gateway retry on transport blip) returns the same id rather
        than starting two workflows. Temporal's
        ``WorkflowAlreadyStartedError`` is swallowed — same as
        ``id_reuse_policy=REJECT_DUPLICATE`` semantics for the
        idempotent-create case.
        """
        req = start_task_lifecycle_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if not req.canonical_url:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "canonical_url is required",
            )
        if not req.branch:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "branch is required",
            )

        workflow_id = task_workflow_id(req.task_id)
        depth = req.clone_depth if req.clone_depth > 0 else 1

        # ADR-046 (M5.1): resolve the project's repository set so the task
        # stand is prepared as a multi-repo container. Best-effort — a
        # state-service outage or missing project_id falls back to the
        # legacy single-repo path (empty ``repos``) rather than blocking
        # the task.
        task_repos: list[TaskRepoSpec] = []
        project_display_name = ""
        if req.project_id:
            state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
            try:
                project_resp = await state_stub.get_project(
                    GetProjectRequest(id=req.project_id),
                )
                project_display_name = project_resp.project.name
                task_repos = [
                    TaskRepoSpec(
                        name=r.name,
                        provider=r.provider or "local",
                        canonical_url=r.canonical_url,
                        local_path=r.local_path,
                        provider_repo_id=r.provider_repo_id,
                        default_branch=r.default_branch or "main",
                        repository_id=r.id,
                        description=r.description,
                    )
                    for r in project_resp.project.repositories
                ]
            except Exception:
                logger.warning(
                    "Task lifecycle: could not resolve repositories for "
                    "project %s — falling back to single-repo mode",
                    req.project_id,
                )
            finally:
                await close_channel_safely(channel)

        logger.info(
            "Starting task lifecycle: task=%s, workflow=%s, vm=%s, branch=%s, repos=%d",
            req.task_id, workflow_id, req.vm_id, req.branch, len(task_repos),
        )

        try:
            await self._client.start_workflow(
                TaskLifecycleWorkflow.run,
                TaskLifecycleInput(
                    task_id=req.task_id,
                    vm_id=req.vm_id,
                    canonical_url=req.canonical_url,
                    branch=req.branch,
                    git_username=req.git_username,
                    git_token=req.git_token,
                    clone_depth=depth,
                    user_id=req.user_id,
                    provider=req.provider,
                    provider_repo_id=req.provider_repo_id,
                    project_name=req.project_name,
                    repository_url=req.repository_url,
                    base_branch=req.base_branch,
                    project_id=req.project_id,
                    repos=task_repos,
                    project_display_name=project_display_name,
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
                # Carry vm_id on the workflow memo so the orphan-reclaim
                # reconciliation sweep can target the agent that owns this
                # task's worktree even after the task row is deleted (the
                # row is the usual vm_id source, but it's gone by then).
                memo={"vm_id": req.vm_id},
            )
        except WorkflowAlreadyStartedError:
            # Idempotency is the explicit goal here — a second
            # StartTaskLifecycle for the same task_id returns the same
            # workflow_id without starting a duplicate execution.
            logger.info(
                "TaskLifecycleWorkflow already running for task=%s — "
                "idempotent re-start, returning existing workflow_id",
                req.task_id,
            )
        except Exception:
            logger.exception(
                "Failed to start TaskLifecycleWorkflow for task=%s",
                req.task_id,
            )
            raise

        return StartTaskLifecycleResponse(workflow_id=workflow_id)

    # ------------------------------------------------------------------
    # Workspace chat (P6.5, T6.10.d)
    # ------------------------------------------------------------------
    #
    # All four RPCs are signal-only — they translate gRPC requests into
    # Temporal workflow signals.  The actual agent dispatch happens
    # inside the workflow's signal handler (see
    # ``TaskLifecycleWorkflow.submit_user_prompt`` etc.).
    #
    # Why signal-only RPCs rather than execute_workflow / activity
    # invocation: the workflow owns the authoritative state for
    # ``_active_prompt_request_ids`` (concurrent-prompt rejection) and
    # is the natural lifecycle anchor — when a task abandons, in-flight
    # prompts are cancelled implicitly because the workflow exits.
    #
    # ``prompt_request_id`` is server-minted on ``submit_user_prompt``
    # because the api-gateway needs it BEFORE the workflow signal
    # lands: the WS handler must subscribe to
    # ``StreamPromptEvents(vm_id, prompt_request_id)`` immediately
    # after submitting (race otherwise — events would be dropped
    # before subscription).  ``uuid4().hex`` matches the pattern
    # established in ``dispatch_to_agent``.
    #
    # ``NOT_FOUND`` is returned (not raised) when the workflow has
    # already terminated — same shape as ``abandon_task``.

    async def submit_user_prompt(
        self,
        submit_user_prompt_request: SubmitUserPromptRequest,
    ) -> SubmitUserPromptResponse:
        req = submit_user_prompt_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.message:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "message is required",
            )

        # T6.10.h — resolve task-row fields the workflow signal needs:
        # session_id (resume vs. fresh), provider + model from
        # backend_config_json (which runner to spawn).  Failures in
        # this read fall through to the safe defaults from the previous
        # iteration so a flapping state-service does not block chat —
        # worst case the runner starts a fresh session this turn.
        session_id, provider, model, mcp_config_path, precommit_command = (
            await self._resolve_task_dispatch_fields(req.task_id)
        )

        prompt_request_id = uuid4().hex
        workflow_id = task_workflow_id(req.task_id)
        logger.info(
            "SubmitUserPrompt: task=%s, workflow=%s, prompt_request_id=%s, "
            "provider=%s, resume=%s",
            req.task_id, workflow_id, prompt_request_id, provider,
            "yes" if session_id else "no",
        )

        try:
            handle = self._client.get_workflow_handle(workflow_id)
            await handle.signal(
                TaskLifecycleWorkflow.submit_user_prompt,
                args=[
                    prompt_request_id,
                    req.message,
                    list(req.attachment_paths),
                    session_id,
                    provider,
                    model,
                    mcp_config_path,
                    # The retired dollar-budget slot: positional, so it stays (see the signal).
                    0.0,
                    precommit_command,
                ],
            )
        except Exception as exc:
            if _is_workflow_not_found(exc):
                raise grpclib.GRPCError(
                    grpclib.const.Status.FAILED_PRECONDITION,
                    f"task {req.task_id} has no running workflow",
                ) from exc
            logger.exception(
                "SubmitUserPrompt failed (task=%s)", req.task_id,
            )
            raise

        return SubmitUserPromptResponse(prompt_request_id=prompt_request_id)

    async def _resolve_task_dispatch_fields(
        self, task_id: str,
    ) -> tuple[str, str, str, str, str]:
        """Resolve ``(session_id, provider, model, mcp_config_path,
        precommit_command)`` from state.

        Returns safe defaults on any read failure: empty session_id
        (fresh runner session) + ``"claude-code"`` provider (the only
        runner shipping in P7's first cut) + empty model (runner picks
        its built-in default) + empty mcp_config_path + empty
        precommit_command (no turn-end gate).

        Why best-effort and not loud-fail: a flapping state-service
        should not break the chat surface.  The user has already
        clicked Send and a 503 here would surface as a confusing error
        when the system can in fact still serve a fresh-session turn.
        The quality gate degrades the same way: a project read that fails
        yields no gate rather than blocking the turn — the gate makes a
        "done" verifiable, it is not a precondition for working.
        """
        import json as _json

        # Defaults match the legacy hardcoded values from before T6.10.h
        # so a state-service flap leaves behaviour unchanged from the
        # T6.10.f baseline.
        default_provider = "claude-code"

        stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            try:
                resp = await stub.get_task(GetTaskRequest(task_id=task_id))
            except Exception:
                logger.warning(
                    "SubmitUserPrompt: state.GetTask failed for task=%s — "
                    "falling back to fresh-session defaults",
                    task_id,
                )
                return (
                    "", default_provider, "",
                    settings.workspace_mcp_config_path, "",
                )
            # The gate command is task-override-then-project-default, so the
            # project's settings are needed too. Same channel, same best-effort
            # posture: a failure here costs the gate, not the turn.
            project_settings_json = ""
            if resp.task.project_id:
                try:
                    project_resp = await stub.get_project(
                        GetProjectRequest(id=resp.task.project_id),
                    )
                    project_settings_json = project_resp.project.settings_json
                except Exception:
                    logger.warning(
                        "SubmitUserPrompt: state.GetProject failed for task=%s "
                        "— turn runs without the project quality gate",
                        task_id,
                    )
        finally:
            await close_channel_safely(channel)

        task = resp.task
        precommit_command = resolve_precommit_command(
            task_backend_config_json=task.backend_config_json,
            project_settings_json=project_settings_json,
        )
        session_id = task.session_id or ""

        provider = default_provider
        model = ""
        mcp_config_path = ""
        if task.backend_config_json:
            try:
                config = _json.loads(task.backend_config_json)
            except (ValueError, TypeError):
                logger.warning(
                    "SubmitUserPrompt: malformed backend_config_json for "
                    "task=%s — using defaults",
                    task_id,
                )
                config = {}
            if isinstance(config, dict):
                provider_raw = config.get("provider")
                if isinstance(provider_raw, str) and provider_raw:
                    provider = provider_raw
                model_raw = config.get("model")
                if isinstance(model_raw, str):
                    model = model_raw
                mcp_raw = config.get("mcp_config_path")
                if isinstance(mcp_raw, str):
                    mcp_config_path = mcp_raw
        # Default to the VM-side AI Council MCP config when the task did not pin
        # one — this connects the worker + mentor claude sessions to the council
        # MCP tools (conventions/knowledge). Without it the bridge runs
        # ``--strict-mcp-config`` with no servers → zero MCP, and the agents
        # fall back to shelling out (slow, can't reach graph-stored rules).
        if not mcp_config_path:
            mcp_config_path = settings.workspace_mcp_config_path
        return (
            session_id, provider, model, mcp_config_path, precommit_command,
        )

    # ------------------------------------------------------------------
    # Control frames addressed to a LIVE runner (answer / cancel)
    # ------------------------------------------------------------------
    #
    # These three do NOT signal the workflow. They dispatch straight to
    # agent-gateway and return the AGENT's verdict — see
    # ``orchestrator_service/agent_control.py`` for why a Temporal signal
    # cannot carry that verdict and what it cost when it silently did not.
    #
    # The workflow's same-named signal handlers still exist and must stay:
    # every live history that ever received one recorded the activity they
    # scheduled, and a replay that no longer schedules it diverges. Nothing
    # here calls them any more.

    async def _control_target(self, task_id: str) -> tuple[str, ControlOutcome | None]:
        """``(vm_id, refusal)`` for a control frame aimed at ``task_id``.

        A refusal short-circuits the dispatch with ``TASK_GONE``. Only a
        genuinely terminal task earns one: a status this service cannot read is
        answered by ASKING the agent, because assuming from a failed read is the
        same guess this whole path exists to stop making.
        """
        stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            resp = await stub.get_task(GetTaskRequest(task_id=task_id))
        except grpclib.GRPCError as exc:
            if exc.status is grpclib.const.Status.NOT_FOUND:
                return "", task_gone("this task no longer exists")
            logger.warning(
                "control frame: state.GetTask failed for task=%s — %s",
                task_id, exc.message or exc.status.name,
            )
            return "", ControlOutcome(
                DeliveryOutcome.UNREACHABLE,
                "Council could not read the task while delivering this",
            )
        except Exception:
            logger.warning(
                "control frame: state.GetTask failed for task=%s", task_id,
                exc_info=True,
            )
            return "", ControlOutcome(
                DeliveryOutcome.UNREACHABLE,
                "Council could not read the task while delivering this",
            )
        finally:
            await close_channel_safely(channel)

        task = resp.task
        if is_terminal_task_status(task.status):
            return "", task_gone(f"this task is {task.status}")
        return task.vm_id or "", None

    async def answer_permission(
        self,
        answer_permission_request: AnswerPermissionRequest,
    ) -> AnswerPermissionResponse:
        req = answer_permission_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.prompt_request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "prompt_request_id is required",
            )
        if not req.request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "request_id is required",
            )
        if req.decision not in ("allow", "deny"):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"decision must be 'allow' or 'deny', got {req.decision!r}",
            )

        vm_id, refusal = await self._control_target(req.task_id)
        result = refusal or await dispatch_control_op(
            vm_id=vm_id,
            rpc_request_json=build_answer_permission_rpc_request(
                request_id=uuid4().hex,
                prompt_request_id=req.prompt_request_id,
                permission_request_id=req.request_id,
                decision=req.decision,
            ),
            expected_branch="answer_permission",
            agent_stub_factory=self._agent_stub_factory,
        )
        return AnswerPermissionResponse(
            outcome=result.outcome, detail=result.detail,
        )

    async def answer_question(
        self,
        answer_question_request: AnswerQuestionRequest,
    ) -> AnswerQuestionResponse:
        req = answer_question_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.prompt_request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "prompt_request_id is required",
            )
        if not req.question_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "question_id is required",
            )

        vm_id, refusal = await self._control_target(req.task_id)
        result = refusal or await dispatch_control_op(
            vm_id=vm_id,
            rpc_request_json=build_answer_question_rpc_request(
                request_id=uuid4().hex,
                prompt_request_id=req.prompt_request_id,
                question_id=req.question_id,
                answer=req.answer,
            ),
            expected_branch="answer_question",
            agent_stub_factory=self._agent_stub_factory,
        )
        return AnswerQuestionResponse(
            outcome=result.outcome, detail=result.detail,
        )

    async def cancel_turn(
        self,
        cancel_turn_request: CancelTurnRequest,
    ) -> CancelTurnResponse:
        req = cancel_turn_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.prompt_request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "prompt_request_id is required",
            )

        vm_id, refusal = await self._control_target(req.task_id)
        result = refusal or await dispatch_control_op(
            vm_id=vm_id,
            rpc_request_json=build_cancel_turn_rpc_request(
                request_id=uuid4().hex,
                prompt_request_id=req.prompt_request_id,
            ),
            expected_branch="cancel_turn",
            # CancelTurn's verdict is ``was_running`` — the agent had a runner
            # for this turn and cancelled it. Its absence is a clean no-op
            # (already finished), not a failure, but the caller still deserves
            # to know which of the two happened.
            verdict_field="was_running",
            agent_stub_factory=self._agent_stub_factory,
        )
        return CancelTurnResponse(outcome=result.outcome, detail=result.detail)

    # ------------------------------------------------------------------
    # MR lifecycle (P8.5, T8.5)
    # ------------------------------------------------------------------

    async def signal_mr_created(
        self,
        signal_mr_created_request: SignalMrCreatedRequest,
    ) -> SignalMrCreatedResponse:
        """Signal ``TaskLifecycleWorkflow.mr_created`` so the workflow
        advances ``active → submitted``.

        Fired by rag-service.``CreateMRForTask`` after a successful forge
        ``CreateMR`` + state writes. Signal-only RPC, idempotent: the
        workflow's sticky ``_mr_created`` flag collapses repeats. A
        terminated workflow surfaces as ``delivered=false`` — the caller
        treats this as best-effort because the persisted task row
        (``status='submitted'`` + ``mr_*`` columns) is authoritative for
        the ``task_mr_poll`` sweep, regardless of workflow health.
        """
        req = signal_mr_created_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        workflow_id = task_workflow_id(req.task_id)
        try:
            handle = self._client.get_workflow_handle(workflow_id)
            await handle.signal(TaskLifecycleWorkflow.mr_created)
        except Exception as exc:
            if _is_workflow_not_found(exc):
                logger.info(
                    "SignalMrCreated: workflow %s not running (terminated "
                    "or never started); DB row still authoritative",
                    workflow_id,
                )
                return SignalMrCreatedResponse(delivered=False)
            logger.exception(
                "SignalMrCreated failed (task=%s)", req.task_id,
            )
            raise
        return SignalMrCreatedResponse(delivered=True)

    # ------------------------------------------------------------------
    # Dev-server preview (T10.4.d, P10; T10.4.followup-e race-safe)
    # ------------------------------------------------------------------

    async def _current_dev_server_status(self, task_id: str) -> str:
        """Return the current persisted status, or the synthetic
        ``NOT_REGISTERED`` when no row exists.

        Used by the pre-flight check in ``start_dev_server`` /
        ``stop_dev_server`` to decide between schedule-workflow,
        200 no-op, and FAILED_PRECONDITION.
        """
        state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            try:
                resp = await state_stub.get_dev_server(
                    GetDevServerRequest(task_id=task_id),
                )
            except grpclib.GRPCError as exc:
                if exc.status == grpclib.const.Status.NOT_FOUND:
                    return DEV_SERVER_NOT_REGISTERED
                raise
            return resp.dev_server.status
        finally:
            await close_channel_safely(channel)

    async def start_dev_server(
        self,
        start_dev_server_request: ProtoStartDevServerRequest,
    ) -> ProtoStartDevServerResponse:
        """Fire ``StartDevServerWorkflow`` for ``task_id`` on ``vm_id``.

        Three-layer concurrency safety (T10.4.followup-e):

        * **L3 pre-flight check**: read the current dev_server status
          from state-service and branch:

          - ``starting`` → idempotent retry; return the deterministic
            workflow id without scheduling a duplicate execution.
          - ``running`` → 200 no-op (already running); same id.
          - ``not_registered`` / ``stopped`` / ``crashed`` → schedule.

        * **L2 shared workflow id** ``dev-server-<task_id>`` with
          ``WorkflowIDReusePolicy.ALLOW_DUPLICATE`` — same id is used
          by ``stop_dev_server`` so Temporal serialises Start vs. Stop
          attempts for the same task at the workflow-engine level (the
          backstop on a race between pre-flight check and start_workflow).

        * **L4 cross-op collision mapping**: when shared-id collision
          fires despite the pre-flight check (race window), the lifecycle
          status changed between read and start — surface
          ``FAILED_PRECONDITION`` (which the api-gateway maps to HTTP
          409) instead of the misleading ``ALREADY_EXISTS`` the old
          code returned.

        The UI polls ``GET /tasks/{id}/dev-server`` for progress.
        """
        req = start_dev_server_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if not req.command:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "command is required",
            )

        workflow_id = f"dev-server-{req.task_id}"

        # L3 pre-flight check.
        current_status = await self._current_dev_server_status(req.task_id)
        if current_status in START_IDEMPOTENT_RETRY_STATUSES:
            logger.info(
                "StartDevServer idempotent retry (status=%s): task=%s",
                current_status, req.task_id,
            )
            return ProtoStartDevServerResponse(workflow_id=workflow_id)
        if current_status in START_NO_OP_STATUSES:
            logger.info(
                "StartDevServer no-op (already running): task=%s",
                req.task_id,
            )
            return ProtoStartDevServerResponse(workflow_id=workflow_id)
        if current_status not in START_PROCEED_STATUSES:
            # Defensive: status value we don't expect (e.g. a future
            # transient state someone introduces without updating the
            # decision sets).  Refuse rather than risk silent skip.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"StartDevServer cannot proceed from status {current_status!r} "
                f"for task {req.task_id}",
            )

        try:
            await self._client.start_workflow(
                StartDevServerWorkflow.run,
                StartDevServerWorkflowInput(
                    task_id=req.task_id,
                    vm_id=req.vm_id,
                    command=req.command,
                    env=dict(req.env),
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            )
        except WorkflowAlreadyStartedError as exc:
            # L4 cross-op collision: pre-flight check authorised Start
            # but a parallel Stop (or earlier Start that briefly
            # transitioned status away) holds the shared workflow id.
            # FAILED_PRECONDITION distinguishes this race from
            # ALREADY_EXISTS — caller retries after current op
            # completes.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"Dev server lifecycle operation in progress for task "
                f"{req.task_id}; retry after current operation completes",
            ) from exc
        logger.info(
            "Started dev-server workflow: task=%s vm=%s workflow=%s",
            req.task_id, req.vm_id, workflow_id,
        )
        return ProtoStartDevServerResponse(workflow_id=workflow_id)

    async def update_toolkit(
        self,
        update_toolkit_request: ProtoUpdateToolkitRequest,
    ) -> ProtoUpdateToolkitResponse:
        """Fire ``UpdateToolkitWorkflow`` to update the agent toolkit on ``vm_id``.

        Fire-and-forget: returns the deterministic workflow id
        (``toolkit-update-<vm_id>``) immediately; the Developer VMs UI
        polls ``GET /vms`` for ``update_status``.  A second trigger while
        one is in flight collides on the shared id and is surfaced as
        ``FAILED_PRECONDITION`` (api-gateway → 409) rather than stacking
        a duplicate update.
        """
        req = update_toolkit_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )

        workflow_id = f"toolkit-update-{req.vm_id}"
        try:
            await self._client.start_workflow(
                UpdateToolkitWorkflow.run,
                UpdateToolkitWorkflowInput(
                    vm_id=req.vm_id,
                    target_bundle_id=req.target_bundle_id,
                    actor_id=req.actor_id,
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
            )
        except WorkflowAlreadyStartedError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"A toolkit update is already in progress for VM {req.vm_id}; "
                f"retry after it completes",
            ) from exc
        logger.info(
            "Started toolkit-update workflow: vm=%s workflow=%s",
            req.vm_id, workflow_id,
        )
        return ProtoUpdateToolkitResponse(workflow_id=workflow_id)

    async def stop_dev_server(
        self,
        stop_dev_server_request: ProtoStopDevServerRequest,
    ) -> ProtoStopDevServerResponse:
        """Fire ``StopDevServerWorkflow`` for ``task_id`` on ``vm_id``.

        Mirrors ``start_dev_server`` concurrency safety
        (T10.4.followup-e):

        * **L3 pre-flight check**:
          - ``not_registered`` / ``stopped`` → 200 no-op (nothing to
            stop; idempotent).
          - ``running`` / ``crashed`` → schedule (Stop on crashed is
            cleanup of the leftover row + Caddy route).
          - ``starting`` → ``FAILED_PRECONDITION`` (cannot Stop a
            Start that's still in its 5s bind-verification window;
            wait for it to complete or crash).

        * **L2 shared workflow id** ``dev-server-<task_id>`` — same as
          Start; Temporal serialises attempts.

        * **L4 cross-op collision mapping**: same FAILED_PRECONDITION
          treatment as Start.
        """
        req = stop_dev_server_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )

        workflow_id = f"dev-server-{req.task_id}"

        # L3 pre-flight check.
        current_status = await self._current_dev_server_status(req.task_id)
        if current_status in STOP_NO_OP_STATUSES:
            logger.info(
                "StopDevServer no-op (status=%s): task=%s",
                current_status, req.task_id,
            )
            return ProtoStopDevServerResponse(workflow_id=workflow_id)
        if current_status in STOP_REJECT_STATUSES:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"Cannot stop dev server for task {req.task_id}: a Start "
                f"is in flight (status={current_status!r}); wait for it "
                f"to complete or crash",
            )
        if current_status not in STOP_PROCEED_STATUSES:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"StopDevServer cannot proceed from status {current_status!r} "
                f"for task {req.task_id}",
            )

        try:
            await self._client.start_workflow(
                StopDevServerWorkflow.run,
                StopDevServerWorkflowInput(
                    task_id=req.task_id, vm_id=req.vm_id,
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            )
        except WorkflowAlreadyStartedError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"Dev server lifecycle operation in progress for task "
                f"{req.task_id}; retry after current operation completes",
            ) from exc
        logger.info(
            "Started dev-server stop workflow: task=%s vm=%s workflow=%s",
            req.task_id, req.vm_id, workflow_id,
        )
        return ProtoStopDevServerResponse(workflow_id=workflow_id)

    async def start_task_analysis(
        self,
        start_task_analysis_request: ProtoStartTaskAnalysisRequest,
    ) -> ProtoStartTaskAnalysisResponse:
        """Fire ``TaskAnalysisWorkflow`` for ``task_id`` (T11.5.c.2.c).

        Fire-and-forget: the L1-L10 pipeline on the task work-tree
        snapshot is minutes-long, so the caller gets the deterministic
        workflow id back immediately and reads the result later via
        task-workspace-service ``GetTaskAnalysisReport``.

        Concurrency: deterministic workflow id ``task-analysis-<task_id>``
        with ``ALLOW_DUPLICATE`` reuse, so a fresh trigger after the
        previous run finished starts a new analysis. A trigger that
        races an in-flight run hits ``WorkflowAlreadyStartedError`` —
        which is **idempotent** here (return the same id), not an error:
        re-clicking "Run analysis" simply tracks the single live run.
        Unlike the dev-server lifecycle there is no persisted state
        machine to guard — the analysis is ephemeral (no graph writes),
        so re-running it is always safe.
        """
        req = start_task_analysis_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )

        workflow_id = f"task-analysis-{req.task_id}"
        try:
            await self._client.start_workflow(
                TaskAnalysisWorkflow.run,
                TaskAnalysisInput(
                    task_id=req.task_id,
                    project_id=req.project_id,
                    vm_id=req.vm_id,
                    languages=list(req.languages),
                    base_commit=req.base_commit,
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            # Idempotent: an analysis for this task is already running.
            # Return its id so the UI keeps polling the same run rather
            # than surfacing a spurious error on a double-click.
            logger.info(
                "StartTaskAnalysis idempotent (already running): task=%s",
                req.task_id,
            )
            return ProtoStartTaskAnalysisResponse(workflow_id=workflow_id)
        logger.info(
            "Started task-analysis workflow: task=%s project=%s vm=%s workflow=%s",
            req.task_id, req.project_id, req.vm_id, workflow_id,
        )
        return ProtoStartTaskAnalysisResponse(workflow_id=workflow_id)

    async def get_task_analysis_status(
        self,
        get_task_analysis_status_request: ProtoGetTaskAnalysisStatusRequest,
    ) -> ProtoGetTaskAnalysisStatusResponse:
        """Report the running/terminal state of ``task-analysis-<task_id>`` (T14.3/KI-13).

        The api-gateway calls this ONLY when task-workspace-service has no
        cached report, to tell "still running" apart from "failed" — without
        it the quality tab spins forever after a workflow failure (the report
        read just 404s, which the UI can't distinguish from "still running").

        Describes the deterministic ``task-analysis-<task_id>`` workflow in
        Temporal and maps its execution status via
        ``_TASK_ANALYSIS_STATUS_MAP``. A workflow that does not exist (never
        run, or history already purged) → ``not_found`` (the read is purely
        observational, so a missing workflow is a normal answer, not an error).
        """
        req = get_task_analysis_status_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        workflow_id = f"task-analysis-{req.task_id}"
        handle = self._client.get_workflow_handle(workflow_id)
        try:
            desc = await handle.describe()
        except RPCError as exc:
            if _is_workflow_not_found(exc):
                return ProtoGetTaskAnalysisStatusResponse(status="not_found")
            raise
        # ``describe().status`` is Optional; a missing status on a live
        # workflow is unexpected → treat it as terminal-unknown (``failed``)
        # so the UI stops spinning rather than polling forever.
        wf_exec_status = desc.status
        if wf_exec_status is None:
            return ProtoGetTaskAnalysisStatusResponse(status="failed")
        return ProtoGetTaskAnalysisStatusResponse(
            status=_TASK_ANALYSIS_STATUS_MAP.get(wf_exec_status, "failed"),
        )

    async def sync_project_branches(
        self,
        sync_project_branches_request: ProtoSyncProjectBranchesRequest,
    ) -> ProtoSyncProjectBranchesResponse:
        """Re-read the project's branches now, and answer with what happened.

        The one trigger in this service that WAITS. Every other start-workflow
        RPC here hands back an id and lets the UI poll a state row, because
        every other one drives work with a durable, user-visible status. A
        branch sweep has none: its whole output is the graph it just wrote, and
        the screen that asks for it is asking whether Council's picture matches
        the repository. "Started, look elsewhere" is not an answer to that.

        The wait is bounded by the caller's own budget and expiring is not a
        failure — the workflow keeps running, ``still_running`` says so, and
        re-reading the branch list shows the result whenever it lands.

        A second call while a sweep is in flight attaches to that sweep
        (``USE_EXISTING``) rather than starting a rival one; both callers then
        get the same answer.

        **A caller that was told "still running" asks about THAT run** (ADR-168):
        every answer names its ``run_id``, and ``follow_run_id`` waits for that run
        and starts nothing. "Start or join" cannot follow a run: a run that died
        is closed, so asking again started a new pass, and the screen went on
        saying "still running" about a run that did not exist when it first asked.
        A run that FAILED is answered as exactly that — ``failed`` and the sentence
        its journal row carries — where it used to escape as an unhandled error.
        """
        req = sync_project_branches_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )

        # proto3 cannot tell "unset" from a literal 0, and a zero budget taken
        # at face value would report every sweep as still running the instant
        # it started. Same trap ``ListMergedMRs.limit`` walked into (B1.3.c).
        budget = req.timeout_seconds or _DEFAULT_BRANCH_SYNC_BUDGET_S
        workflow_id = branch_sync_workflow_id(req.project_id)

        if req.follow_run_id:
            # Typed through the workflow's run method, like the start below. A handle got by id
            # alone decodes the result as a plain dict: measured on the stand 2026-09-25, every
            # follow of a run that had FINISHED raised on it — a 500 per follow, and after five
            # of them the gateway's breaker closed every orchestrator call for thirty seconds.
            handle = self._client.get_workflow_handle_for(
                SyncBranchesWorkflow.run, workflow_id, run_id=req.follow_run_id,
            )
            run_id = req.follow_run_id
        else:
            handle = await self._client.start_workflow(
                SyncBranchesWorkflow.run,
                SyncBranchesInput(
                    project_id=req.project_id,
                    user_id=req.user_id,
                    # A person pressed the button. The journal keeps that apart
                    # from the scheduled pass, so the branches screen cannot
                    # report a click as system freshness (audit AF-204).
                    trigger=TRIGGER_MANUAL,
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
            # The run started or joined — the one the answers below are about.
            run_id = handle.result_run_id or ""

        try:
            result = await asyncio.wait_for(handle.result(), timeout=budget)
        except TimeoutError:
            # Cancels the client-side poll, never the workflow.
            logger.info(
                "Branch sync for project %s outlived its %.0fs budget — "
                "still running as %s (run %s)", req.project_id, budget, workflow_id, run_id,
            )
            return ProtoSyncProjectBranchesResponse(
                still_running=True, workflow_id=workflow_id, run_id=run_id,
            )
        except RPCError as exc:
            # A followed run Temporal no longer holds — retention took it, or it never existed —
            # is the caller's wrong id, answered NOT_FOUND (the gateway's 404), never the 500 an
            # unhandled RPCError becomes. Anything else Temporal says is a different fact.
            if req.follow_run_id and _is_workflow_not_found(exc):
                raise grpclib.GRPCError(
                    grpclib.const.Status.NOT_FOUND,
                    f"no branch pass {req.follow_run_id} of project {req.project_id} is known to "
                    "Temporal — it ended too long ago or never existed; start a new pass",
                ) from exc
            raise
        except WorkflowFailureError as exc:
            # The workflow fails with the sentence its journal row carries, so this reads the
            # same words (``SyncBranchesWorkflow._journal_failed_pass``).
            failure = human_reason(exc)
            logger.warning(
                "Branch sync for project %s failed (run %s): %s",
                req.project_id, run_id, failure,
            )
            return ProtoSyncProjectBranchesResponse(
                failed=True, failure=failure, workflow_id=workflow_id, run_id=run_id,
            )

        logger.info(
            "Branch sync for project %s: repos=%d branches=%d edges=%d "
            "deleted=%d refused=%d errors=%d overlays=%d deferred=%d dormant=%d "
            "inactive=%d pending=%d converged=%s",
            req.project_id, result.repos_synced, result.branches_upserted,
            result.edges_written, result.marked_deleted,
            len(result.refused), len(result.errors),
            len(result.stale_overlays), result.overlays_deferred,
            result.overlays_dormant, result.overlays_inactive,
            result.branches_pending, result.converged,
        )
        return ProtoSyncProjectBranchesResponse(
            repos_synced=result.repos_synced,
            branches_upserted=result.branches_upserted,
            edges_written=result.edges_written,
            marked_deleted=result.marked_deleted,
            refused=list(result.refused),
            errors=list(result.errors),
            workflow_id=workflow_id,
            run_id=run_id,
            # What the sweep refreshed, and what it deliberately left for later.
            # The person who pressed the button is the one entitled to know that
            # 84 more overlays lag and 690 branches were judged dormant.
            # Ordered and finished, from the same measurement the journal row carries
            # (audit AF-256). The person who pressed the button is the one entitled to know
            # that the pass asked for ninety rebuilds and completed five — one number could
            # only ever answer one of those two questions.
            overlays_ordered=len(result.stale_overlays),
            overlays_rebuilt=result.overlays_rebuilt,
            nothing_to_sweep=result.nothing_to_sweep,
            overlays_deferred=result.overlays_deferred,
            overlays_dormant=result.overlays_dormant,
            overlays_inactive=result.overlays_inactive,
            branches_pending=result.branches_pending,
            converged=result.converged,
            # What the pass repaired and left for later (ADR-167, ADR-168), as measured: a None
            # stays absent on the wire, the same answer the journal row gives.
            anchors_readmitted=result.anchors_readmitted,
            anchors_undecided=result.anchors_undecided,
            deletions_deferred=result.deletions_deferred,
            content_merges_unchecked=result.content_merges_unchecked,
        )

    async def seed_project_knowledge(
        self,
        seed_project_knowledge_request: ProtoSeedProjectKnowledgeRequest,
    ) -> ProtoSeedProjectKnowledgeResponse:
        """Start a history seed for this project now, and hand back its id.

        Deliberately NOT waiting, unlike ``sync_project_branches``. That one waits because a
        branch sweep's whole output IS the graph it just wrote and the screen asking for it
        is asking whether the picture matches the repository. This seed's budget is thirty
        minutes PER REPOSITORY, its output is a queue of drafts, and its outcome lands in a
        journal the same screen reads — so "started, and here is where the result appears" is
        a complete answer rather than a deflection.

        A second call while a run is in flight ATTACHES to it rather than starting a rival,
        and the response says which happened: a button that reports "started" for a run it
        merely joined teaches an operator to press it twice.

        ``include_seeded`` is on, because this path is the human asking. Seeding is idempotent
        by construction (one unit of work holds at most one draft slot), so answering an
        explicit request with "already done" would be refusing a safe operation.
        """
        req = seed_project_knowledge_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )

        # Read the roster BEFORE starting, so a project with no forge repository gets an
        # answer it can act on instead of a workflow id pointing at a run that does nothing.
        targets = await list_repositories_to_seed(req.project_id, True)  # noqa: FBT003
        if not targets.resolved:
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                f"Could not read the project's repositories: {targets.error}",
            )
        if not targets.targets:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "This project has no forge repository, so there is no merge-request history "
                "to seed from. Connect a repository to a forge first.",
            )
        if not any(t.owner_id for t in targets.targets):
            # A precise cause, not a generic refusal: merge requests are listed under the
            # project OWNER's forge token (ADR-024 §3), and without one there is nothing to
            # list them with. Telling the operator to retry would waste their time.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "This project has no owner with forge credentials, so its merge requests "
                "cannot be listed. Set a project owner who has connected the forge.",
            )

        workflow_id = seed_workflow_id(req.project_id)

        # Whether a run was ALREADY going has to be asked before starting, because
        # `USE_EXISTING` attaches silently: it neither raises nor reports which happened, so
        # a `started` derived from the start call alone reads `true` in both cases. Measured
        # live — pressing the button twice reported "started" twice while the second press
        # had merely joined the first. That is the failure mode this programme keeps finding
        # in its own metrics: a value that cannot tell the two outcomes apart is not a signal.
        #
        # The race between two simultaneous presses is left to `USE_EXISTING`, which makes it
        # harmless; both may then report "started", which is a far smaller lie than always.
        started = True
        try:
            described = await self._client.get_workflow_handle(workflow_id).describe()
            started = described.status != WorkflowExecutionStatus.RUNNING
        except RPCError as exc:
            if not _is_workflow_not_found(exc):
                raise
            # Never run before — nothing to attach to.

        if started:
            await self._client.start_workflow(
                SeedProjectKnowledgeWorkflow.run,
                SeedProjectKnowledgeInput(
                    project_id=req.project_id,
                    user_id=req.user_id,
                    triggered_by=req.user_id or "manual",
                    include_seeded=True,
                ),
                id=workflow_id,
                task_queue=settings.task_queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )

        logger.info(
            "Knowledge seed requested for project %s: workflow=%s repos=%d started=%s",
            req.project_id, workflow_id, len(targets.targets), started,
        )
        return ProtoSeedProjectKnowledgeResponse(
            workflow_id=workflow_id,
            started=started,
            repositories=len(targets.targets),
        )

    async def purge_project(
        self, purge_project_request: ProtoPurgeProjectRequest,
    ) -> ProtoPurgeProjectResponse:
        """Mark the project and start its deletion or clear in the background (ADR-180).

        The mark comes first and is state-service's to refuse: a different kind still running,
        or no such project. Only a marked project gets a run, so a run never starts for a purge
        nobody can see. Asking for the same purge again attaches to a run that is going and
        starts a new one that resumes after a failure.
        """
        req = purge_project_request
        if not req.project_id:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, "project_id is required")
        if req.kind not in (PURGE_DELETE, PURGE_CLEAR):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"a purge is 'delete' or 'clear', not {req.kind!r}",
            )
        state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            # State-service's refusals (NOT_FOUND, FAILED_PRECONDITION) carry the sentence the
            # person reads; they pass through as they are.
            project = await state_stub.set_project_purge(SetProjectPurgeRequest(
                project_id=req.project_id, kind=req.kind, requested_by=req.requested_by,
            ))
        finally:
            await close_channel_safely(channel)

        workflow_id = project_purge_workflow_id(req.project_id, req.kind)
        try:
            started = await self._start_unless_running(
                workflow_id,
                ProjectPurgeWorkflow.run,
                ProjectPurgeInput(
                    project_id=req.project_id, kind=req.kind, requested_by=req.requested_by,
                    company_id=project.company_id,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — the reason goes on the project, then up
            # The mark is set. Without its reason the project would read "deleting" with no run
            # behind it and nothing to press; with it, it reads stopped, and asking again starts.
            what = "deletion" if req.kind == PURGE_DELETE else "clear"
            reason = f"The {what} could not be started: {exc}. Asking again starts it."
            logger.warning("Purge %s could not be started", workflow_id, exc_info=True)
            await _record_purge_error(req.project_id, reason)
            raise grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, reason) from exc
        logger.warning(
            "Project %s requested: id=%s name=%s by_user=%s workflow=%s started=%s",
            "deletion" if req.kind == PURGE_DELETE else "clear",
            req.project_id, project.name, req.requested_by or "-", workflow_id, started,
        )
        return ProtoPurgeProjectResponse(workflow_id=workflow_id, started=started)

    async def purge_orphan_scope(
        self, purge_orphan_scope_request: ProtoPurgeOrphanScopeRequest,
    ) -> ProtoPurgeOrphanScopeResponse:
        """Purge a gone project's graph data, re-checking what the report judged (ADR-180).

        The report may be hours old; a project id can come back to life (an import, a restore)
        and a scope can be written to since. So: the project must be NOT_FOUND by id now, the
        scope must hold nothing authored, and it must have been quiet for the whole window
        — judged by the same function the sweep uses.
        """
        req = purge_orphan_scope_request
        if not req.project_id:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, "project_id is required")
        await _require_project_gone(req.project_id)
        described = await _describe_scope(req.project_id)
        if not described.nodes:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"nothing is left under {req.project_id} — the report is older than its last purge",
            )
        verdict, reason = judge_orphan(
            described, now=datetime.now(UTC), quiet_seconds=settings.orphan_data_quiet_seconds,
        )
        if verdict != VERDICT_PURGEABLE:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"not purged — {reason}",
            )
        workflow_id = orphan_purge_workflow_id(req.project_id)
        started = await self._start_unless_running(
            workflow_id,
            OrphanPurgeWorkflow.run,
            OrphanPurgeInput(project_id=req.project_id, confirmed_by=req.confirmed_by),
        )
        logger.warning(
            "Orphan data purge requested: project_id=%s nodes=%d by_user=%s started=%s",
            req.project_id, described.nodes, req.confirmed_by or "-", started,
        )
        return ProtoPurgeOrphanScopeResponse(workflow_id=workflow_id, started=started)

    async def _start_unless_running(
        self, workflow_id: str, run: Any, arg: Any,  # noqa: ANN401 — a workflow's run and its input
    ) -> bool:
        """Start the workflow unless a run with this id is going; True when this call started it.

        Asked before starting, because ``USE_EXISTING`` attaches silently and a "started" derived
        from the start call alone would read true in both cases (the seed's lesson).
        """
        try:
            described = await self._client.get_workflow_handle(workflow_id).describe()
            if described.status == WorkflowExecutionStatus.RUNNING:
                return False
        except RPCError as exc:
            if not _is_workflow_not_found(exc):
                raise
        await self._client.start_workflow(
            run, arg,
            id=workflow_id,
            task_queue=settings.task_queue,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        return True

    async def suggest_branch_name(
        self,
        suggest_branch_name_request: ProtoSuggestBranchNameRequest,
    ) -> ProtoSuggestBranchNameResponse:
        """Draft a git branch name from the task title, synchronously.

        The second trigger in this service that WAITS (after
        ``sync_project_branches``), and the only one ferrying a one-shot LLM
        generation: a New Task dialog click needs the name back inline. Starts
        a short-lived ``SuggestBranchNameWorkflow`` that dispatches the host
        ``run_suggest_branch_name`` activity on the dedicated agent-jobs queue
        and awaits its result within the caller's budget.

        Unlike ``sync_project_branches`` there is no ``still_running`` answer:
        a branch-name draft that outlived its budget is simply a failed click —
        the operator retries. A timeout therefore raises UNAVAILABLE rather than
        returning a partial result. The id is unique per click (not
        deterministic): every press is an independent generation, never a
        re-attach to an in-flight one.
        """
        req = suggest_branch_name_request
        if not req.task_title.strip():
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_title must not be empty",
            )
        budget = req.timeout_seconds or _DEFAULT_SUGGEST_BRANCH_BUDGET_S
        workflow_id = f"suggest-branch-{uuid4().hex}"
        handle = await self._client.start_workflow(
            SuggestBranchNameWorkflow.run,
            SuggestBranchNameInput(
                task_title=req.task_title.strip(),
                user_id=req.user_id,
            ),
            id=workflow_id,
            task_queue=settings.task_queue,
        )
        try:
            # The budget, then the window for a verdict the workflow already holds
            # (`verdict_wait`): a job nobody took names the worker, not our clock.
            branch_name = await await_verdict(handle, budget)
        except TimeoutError:
            # Cancels the client-side wait, never the workflow. The draft is
            # worthless by now — report the timeout, let the operator retry.
            # The user id is the audit trail for the spend attempt (the task
            # title stays out of the log — PII).
            logger.info(
                "SuggestBranchName outlived its %.0fs budget (%s, user=%s)",
                budget, workflow_id, req.user_id,
            )
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "branch-name generation timed out — try again",
            ) from None
        except Exception as exc:
            # Activity/workflow failure — surface the activity's own cause, not
            # Temporal's wrapper ("Activity task failed" tells nobody anything).
            # The user id carries the audit trail; the task title stays out
            # (PII).
            reason = activity_reason(exc)
            logger.warning(
                "SuggestBranchName failed (%s, user=%s): %s",
                workflow_id, req.user_id, reason,
            )
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                f"branch-name generation failed: {reason}",
            ) from exc
        # Audit trail for the spend: who triggered the run. The task title
        # and the drafted name stay out of the log (PII).
        logger.info(
            "SuggestBranchName completed (%s, user=%s)", workflow_id, req.user_id,
        )
        return ProtoSuggestBranchNameResponse(branch_name=branch_name)

    async def resolve_review_bases(
        self,
        resolve_review_bases_request: ProtoResolveReviewBasesRequest,
    ) -> ProtoResolveReviewBasesResponse:
        """Which of the named commits exist in the REVIEW's own clone.

        The third trigger here that WAITS, and the reason is the same as the
        other two: the caller wants an answer, not an acknowledgement. A
        developer's pre-commit hook is blocked learning whether the base it
        reported is real on our side, and a one-way transport would discard
        exactly that.

        **Never raises on a failed fetch, and that is the contract.** Every
        failure comes back as a REASON under the key that names who repairs it —
        the project's configuration (`unaddressable_reason`), our side
        (`unreadable_reason`), or git's answer that the commit is not there
        (`unresolved_reason`) — because a review's product is a review, and
        losing the run over a fetch costs more than reporting what could not be
        reached. Only an unusable REQUEST is a gRPC error.

        Each reason is a FINISHED sentence ending in the review's verdict: this
        check exists only to gate a review, so the reasons below are written the
        way the workflow writes its own, and the caller prints them rather than
        wrapping them in a second verdict.

        The id is unique per call: two hooks asking about the same repository are
        two independent questions, and re-attaching one to the other's in-flight
        run would hand it an answer about a different `wanted` set.
        """
        req = resolve_review_bases_request
        missing = [
            name for name, value in (
                ("project_id", req.project_id),
                ("repo_id", req.repo_id),
            ) if not value.strip()
        ]
        if missing:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "a review clone is addressed by project and repository; "
                f"missing: {', '.join(missing)}",
            )

        workflow_id = f"review-bases-{uuid4().hex}"
        handle = await self._client.start_workflow(
            ResolveReviewBasesWorkflow.run,
            ResolveReviewBasesInput(
                project_id=req.project_id,
                repo_id=req.repo_id,
                # No `remote`: where the repository lives is read from the row
                # Council keeps, inside the workflow (`resolve_review_identity`).
                wanted=list(req.wanted),
                # Always true from here. The field exists so histories recorded
                # BEFORE the identity read decode it as False and replay the
                # sequence they were written with; nothing about this call
                # wants it off, because a checkout fetched with no identity
                # cannot reach a private repository.
                resolve_identity=True,
            ),
            id=workflow_id,
            task_queue=settings.task_queue,
        )
        # READ, never recomputed: the gateway derives its transport deadline
        # from this same function, and it cannot import this service. Two
        # `+ 30`s would be two caps, and the shorter one wins in silence.
        budget = resolve_bases_wait_seconds()
        try:
            outcome = await asyncio.wait_for(handle.result(), timeout=budget)
        except TimeoutError:
            # Reported as a REASON, not raised. A hook that cannot learn whether
            # its base resolves must refuse the review — and it can only do that
            # if it gets an answer shaped like every other answer. An
            # UNAVAILABLE here would make "we could not look" indistinguishable
            # from "the orchestrator is down", one hop from a caller that has to
            # tell a developer which it was.
            logger.warning(
                "ResolveReviewBases outlived its %.0fs budget (%s, repo=%s)",
                budget, workflow_id, req.repo_id,
            )
            return ProtoResolveReviewBasesResponse(
                unreadable_reason=(
                    f"resolving the review base outlived its {budget:.0f}s budget; "
                    f"nothing was learned about the {len(req.wanted)} commit(s) "
                    f"asked about. Nothing was reviewed. Next step: run the review "
                    f"again, and if the check keeps outliving its budget, look at "
                    f"the orchestrator's review clone of this repository"
                ),
            )
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            # Since 2026-09-22 the workflow answers every settled and transient
            # failure of ITS OWN as data, so what reaches here is the machinery:
            # Temporal unreachable, a workflow task that could not run.
            reason = activity_reason(exc)
            logger.warning(
                "ResolveReviewBases failed (%s, repo=%s): %s",
                workflow_id, req.repo_id, reason, exc_info=True,
            )
            return ProtoResolveReviewBasesResponse(
                unreadable_reason=(
                    f"the review clone could not be asked: {reason}. Nothing was "
                    f"reviewed. Next step: check that the orchestrator and its "
                    f"Temporal worker are running, then run the review again"
                ),
            )

        logger.info(
            "ResolveReviewBases resolved %d of %d (%s, repo=%s)",
            len(outcome.get("resolvable", ())), len(req.wanted),
            workflow_id, req.repo_id,
        )
        # Every key the workflow SETS crosses. `deepened` is a cost signal and
        # `unresolved_reason` exists only on the dug-to-the-limit answer, so a
        # mapper that forwarded "the obvious three" would drop the one field
        # that separates a shallow clone from a fictional base. One key of the
        # ACTIVITY deliberately does not: `credential_reason` is composed into
        # `unreadable_reason` by the workflow when the fetch failed, and when it
        # succeeded it describes an anonymous fetch that worked.
        return ProtoResolveReviewBasesResponse(
            resolvable=list(outcome.get("resolvable", ())),
            unresolved_reason=outcome.get("unresolved_reason", ""),
            unreadable_reason=outcome.get("unreadable_reason", ""),
            unaddressable_reason=outcome.get("unaddressable_reason", ""),
            deepened=bool(outcome.get("deepened", False)),
        )

    async def abandon_task(
        self,
        abandon_task_request: AbandonTaskRequest,
    ) -> AbandonTaskResponse:
        """Mark a task abandoned and tear down its workflow.

        User intent ("I'm done with this task") is decoupled from
        workflow health — a stuck, broken, or non-deterministic
        ``TaskLifecycleWorkflow`` must never block the user from
        abandoning. The flow is:

        1. ``state-service.UpdateTask(status='abandoned')`` — the
           authoritative state change visible to the UI. Idempotent on
           an already-abandoned row; surfaces ``NOT_FOUND`` as
           ``NOT_FOUND`` so the caller renders 404 for a hard-deleted
           row.
        2. ``workflow.terminate()`` — best-effort cleanup of the open
           execution. Termination beats signalling here because a
           workflow whose tasks fail (e.g. non-determinism after a
           code rollout that renamed an activity) silently swallows
           signals — they queue but the worker never gets through a
           workflow task to observe the abandon flag. Termination
           bypasses the workflow event loop entirely.

        ``workflow_id`` in the response is the terminated workflow's id
        (empty when no live execution existed — ``RPCError(NOT_FOUND)``
        from Temporal). Either way the DB is now ``abandoned``; the
        field is informational for tracing.
        """
        req = abandon_task_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        workflow_id = task_workflow_id(req.task_id)
        logger.info(
            "Abandoning task: task=%s, workflow=%s",
            req.task_id, workflow_id,
        )

        # --- Step 1: persist the terminal status. ---
        # NOT_FOUND from state-service propagates as a gRPC NOT_FOUND so
        # the api-gateway maps it to 404; UNAVAILABLE / other errors
        # propagate so the caller can retry. We do NOT swallow these to
        # surface "DB is broken" rather than silently confirming the
        # abandon.
        state_stub, channel = create_stub(StateServiceStub, settings.state_service_host)
        try:
            await state_stub.update_task(
                UpdateTaskRequest(task_id=req.task_id, status="abandoned"),
            )
        finally:
            await close_channel_safely(channel)

        # --- Step 2: terminate the workflow (best-effort cleanup). ---
        # Missing or already-terminal workflow surfaces as
        # ``RPCError(NOT_FOUND)`` — fine; the DB is the source of truth
        # and is already correct. Other Temporal errors (network blip
        # to the front-end, namespace issue) are logged but not raised:
        # the user-visible operation succeeded at Step 1; a janitor
        # sweep can mop up zombie workflows.
        try:
            handle = self._client.get_workflow_handle(workflow_id)
            await handle.terminate(reason="user abandoned task")
        except Exception as exc:
            if _is_workflow_not_found(exc):
                logger.info(
                    "Workflow %s not running — abandon left no workflow "
                    "to terminate",
                    workflow_id,
                )
                return AbandonTaskResponse(workflow_id="")
            logger.warning(
                "Failed to terminate workflow %s after abandoning task=%s "
                "(state already persisted as abandoned): %s",
                workflow_id, req.task_id, exc,
            )
        return AbandonTaskResponse(workflow_id=workflow_id)


