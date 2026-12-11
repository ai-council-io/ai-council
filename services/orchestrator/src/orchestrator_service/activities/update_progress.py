from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.state.v1 import (
    CreateJobRequest,
    JobNotices,
    JobStatus,
    StateServiceStub,
    UpdateJobStatusRequest,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    is_upstream_fault_or_connection_error,
)
from ai_council_shared.resilience import retry_with_backoff
from temporalio import activity

from orchestrator_service.config import settings
from orchestrator_service.failure_messages import exception_said

logger = logging.getLogger(__name__)

#: How many times one job-status write is offered to state-service before it is given up on.
#:
#: The write rides a state-service restart otherwise: measured 2026-09-28 on the stand, an
#: analysis finished three seconds after state-service came back up, its `completed` write was
#: refused, and the job row stayed `ANALYZING 89 %` for a workflow that had ended. The waits
#: between attempts — 0.5, 1 and 2 s — fit inside the 10-second `start_to_close` the workflow
#: gives this activity. A write that is retried is safe: it REPLACES the job's status rather than
#: adding to it, and the workflow awaits it before its next step.
_STATUS_WRITE_ATTEMPTS = 4


@retry_with_backoff(
    max_attempts=_STATUS_WRITE_ATTEMPTS,
    min_wait=0.5,
    max_wait=2.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _write_job_status(request: UpdateJobStatusRequest) -> None:
    """One write on a channel of its own — a refused connection means the peer restarted, and
    the next attempt must not reuse the channel that saw it go. Only a transport failure or a
    server fault is asked again; an answer about the request itself is final."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.update_job_status(request)
    finally:
        await close_channel_safely(channel)

_STATUS_MAP = {
    "running": JobStatus.RUNNING,
    "completed": JobStatus.COMPLETED,
    "failed": JobStatus.FAILED,
    "cancelled": JobStatus.CANCELLED,
}


@activity.defn
async def update_job_progress(
    job_id: str,
    status: str,
    current_layer: str = "",
    progress: float = 0.0,
    error_message: str = "",
    repo_heads_json: str = "",
    notices: list[str] | None = None,
    commits_json: str = "",
) -> dict[str, Any]:
    """Activity: update job progress in state-service.

    Args:
        job_id: job identifier in state-service
        status: job status (running, completed, failed, cancelled)
        current_layer: current analysis layer being processed
        progress: overall progress (0.0 - 1.0)
        error_message: error details (for failed status)
        repo_heads_json: per-repo analysed heads, on the final update
        notices: what the run tells its reader that is NOT a failure. A list REPLACES the job's
            notices (an empty one clears them); ``None`` — every running update — leaves them
        commits_json: ``{repo: {sha, subject, committed_at}}`` — the commit each repository
            stands on as the run starts (ADR-203), sent once on the "parsing" update; empty
            leaves the stored commits as they are

    Returns:
        Dict with update result
    """
    proto_status = _STATUS_MAP.get(status, JobStatus.RUNNING)

    try:
        await _write_job_status(
            UpdateJobStatusRequest(
                id=job_id,
                status=proto_status,
                current_layer=current_layer or None,
                progress=progress,
                error_message=error_message or None,
                repo_heads_json=repo_heads_json or None,
                notices=JobNotices(items=list(notices)) if notices is not None else None,
                commits_json=commits_json or None,
            )
        )

        logger.info(
            "Job progress updated: job=%s, status=%s, layer=%s, progress=%.2f",
            job_id,
            status,
            current_layer,
            progress,
        )

        return {"success": True, "job_id": job_id, "status": status}

    except Exception as exc:
        logger.exception("Failed to update job progress: job=%s", job_id)
        return {"success": False, "job_id": job_id, "error": exception_said(exc)}


@activity.defn
async def create_analysis_job(project_id: str) -> str:
    """Activity: create a job row in state-service for a sweep-initiated run.

    ``AnalyzeProjectWorkflow`` calls this when its input carries no ``job_id``
    (nightly / push-poll sweeps start children directly, bypassing the servicer
    path that normally creates the job), so every analysis is visible in the UI
    regardless of the initiator.

    Errors-as-data: returns the new job id, or ``""`` when state-service is
    unreachable — the analysis then proceeds without progress reporting (the
    same degradation the servicer path allows). No synthetic-UUID fallback: a
    job id that state-service never saw would only make every subsequent
    progress update fail.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.create_job(CreateJobRequest(project_id=project_id))
        logger.info(
            "Analysis job created: job=%s, project=%s", resp.job.id, project_id,
        )
        return resp.job.id
    except Exception:
        logger.exception("Failed to create analysis job: project=%s", project_id)
        return ""
    finally:
        await close_channel_safely(channel)
