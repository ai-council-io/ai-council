from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.orchestrator.v1 import (
    CancelAnalysisRequest as ProtoCancelAnalysis,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartAnalysisRequest as ProtoStartAnalysis,
)
from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob,
    JobStatus,
)
from ai_council_proto.ai_council.state.v1 import (
    GetJobRequest as ProtoGetJob,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateJobStatusRequest as ProtoUpdateJob,
)
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.config import settings
from api_gateway.dependencies import admit_company_work, enforce_project_permission
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http, grpc_error_to_http_text
from api_gateway.schemas.analysis import (
    AnalysisProgressResponse,
    AnalysisResponse,
    StartAnalysisRequest,
)
from api_gateway.schemas.jobs import start_commits
from api_gateway.timestamps import timestamp_to_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/analysis", tags=["analysis"])


async def _load_job(grpc_pool: GRPCClientPool, job_id: str) -> AnalysisJob:
    """Fetch an analysis job by id, resolving its owning project.

    Shared by ``get_progress`` and ``cancel_analysis``: both carry a ``job_id``
    but must gate on the job's ``project_id`` before touching any job data.
    Maps a missing job — a state-service ``NOT_FOUND`` or a (shouldn't-happen)
    row without a ``project_id`` — to 404; other gRPC errors to 500; a dead
    channel to 503. Raised ``HTTPException``s propagate to the caller unchanged.
    """
    try:
        resp = await grpc_pool.state.get_job(ProtoGetJob(id=job_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Analysis job not found: {job_id}",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    job = resp.job
    if not job.project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Analysis job not found: {job_id}",
        )
    return job


@router.post(
    "",
    response_model=AnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_analysis(
    request: Request,
    body: StartAnalysisRequest,
) -> dict[str, Any]:
    """Start project analysis."""
    # Tenant isolation + write gate (ADR-041 phase 3.3.c): starting analysis mutates
    # the project's analysis/quality data, so require ``quality:edit`` on the
    # body-supplied project (mirrors the ``reanalyze`` router). Gated FIRST — a
    # cross-company / unauthorized caller must not even reach the kill-switch
    # no-op below. The hook-driven auto-reanalysis path posts under the admin
    # ``aic_`` token, which bypasses via platform-admin, so the benign no-op is
    # preserved for it.
    await enforce_project_permission(
        request, body.project_id, feature="quality", action="edit",
    )

    # What makes a request a HOOK request is that it NAMES a change set — not that the set
    # turned out to be non-empty. ``model_fields_set`` answers exactly that: the MCP tool and
    # the UI send no ``changed_files`` key at all, so a person's full analysis is untouched.
    #
    # Read by truthiness, an empty list fell through to the full-analysis path, and production
    # measured the cost on 2026-09-17: ``hook_json_string_array`` answers ``[]`` when neither
    # ``jq`` nor ``python3`` can encode the list, so a hook saying "nothing to do" asked for a
    # whole-project analysis on every Stop with uncommitted changes — 13 of big-crm's 21
    # analyses in one day, eleven of them resolving to the same head.
    hook_request = "changed_files" in body.model_fields_set
    # One list for the three readers below. `changed_files` is optional AND nullable, so
    # `{"changed_files": null}` is a hook request naming no files — a shape the emptiness
    # check answers and the two readers after it must never meet as a None.
    changed_files = body.changed_files or []

    # An empty change set is answered first, and before the kill-switch: the request asked for
    # no work, which is true whether or not auto-reanalysis is on. The 202 is benign because the
    # caller is a fire-and-forget hook that must not be handed an error.
    if hook_request and not changed_files:
        logger.info(
            "Ignoring hook-triggered analysis for project %s: it named no changed files",
            body.project_id,
        )
        return {
            "job_id": "",
            "project_id": body.project_id,
            "status": "ignored",
            "message": "no changed files",
        }

    # Server-side kill-switch for the convention-system hooks' auto-reanalysis.
    # Those hooks POST with ``changed_files`` on every turn with uncommitted
    # changes; when auto-reanalysis is disabled we ignore them (return a benign
    # 202 so the fire-and-forget hook doesn't error) WITHOUT touching the
    # users' locally-installed hooks. Manual/UI full analyses carry no
    # ``changed_files`` and are never affected.
    if hook_request and not settings.auto_reanalysis_enabled:
        logger.info(
            "Auto-reanalysis disabled — ignoring hook-triggered incremental "
            "analysis for project %s (%d changed file(s))",
            body.project_id, len(changed_files),
        )
        return {
            "job_id": "",
            "project_id": body.project_id,
            "status": "ignored",
            "message": "auto-reanalysis disabled",
        }

    job_id = await queue_analysis(request, body.project_id, body.layers or [], changed_files)
    return {
        "job_id": job_id,
        "project_id": body.project_id,
        "status": "pending",
        "message": "Analysis started",
    }


async def queue_analysis(
    request: Request, project_id: str, layers: list[str], changed_files: list[str],
) -> str:
    """Submit analysis after the caller has checked project access and its trigger policy."""
    # The gateway extension may refuse the company an analysis (ADR-230); the kill-switch no-op
    # above is never refused.
    await admit_company_work(request)

    grpc_pool = request.app.state.grpc_pool
    # Forward the authenticated caller's id so the orchestrator can mint forge
    # clone credentials under their identity (mirrors task.user_id). Empty for
    # unauthenticated/system callers — the orchestrator then falls back to the
    # project owner, then an admin.
    user_id = getattr(request.state, "user_id", "") or ""
    try:
        # Start workflow via orchestrator (it creates the job internally)
        resp = await grpc_pool.orchestrator.start_analysis(
            ProtoStartAnalysis(
                project_id=project_id,
                layers=layers,
                changed_files=changed_files,
                user_id=user_id,
            )
        )

        return resp.job_id
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to start analysis")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{job_id}", response_model=AnalysisProgressResponse)
async def get_progress(request: Request, job_id: str) -> dict[str, Any]:
    """Get analysis job progress."""
    grpc_pool = request.app.state.grpc_pool
    # The route carries a ``job_id``, not a ``project_id``: resolve the job's
    # project FIRST, then gate on ``quality:view`` before returning any job data
    # (tenant isolation; ADR-041 phase 3.3.c). ``enforce_project_permission`` runs
    # OUTSIDE the try/except so its 403/404 propagate instead of being masked as
    # a 500 by the generic handler.
    j = await _load_job(grpc_pool, job_id)
    await enforce_project_permission(
        request, j.project_id, feature="quality", action="view",
    )
    return {
        "job_id": j.id,
        "status": j.status.name if j.status else "UNKNOWN",
        # Rounded, not truncated: ``progress`` is float32 on the wire, so a stored 89 arrives as
        # 0.889999986 and ``int()`` read it as 88.
        "progress_percent": round(j.progress * 100) if j.progress <= 1.0 else round(j.progress),
        "current_layer": j.current_layer or None,
        "error_message": j.error_message or None,
        "started_at": timestamp_to_iso(j.started_at),
        "finished_at": timestamp_to_iso(j.finished_at),
        "repo_heads": (
            json.loads(j.repo_heads_json) if j.repo_heads_json else None
        ),
        "notices": list(j.notices),
        "commits": start_commits(j.commits_json),
    }


@router.post("/{job_id}/cancel", status_code=status.HTTP_200_OK)
async def cancel_analysis(request: Request, job_id: str) -> dict[str, Any]:
    """Cancel an analysis job."""
    grpc_pool = request.app.state.grpc_pool
    # Resolve the job's project and gate on ``quality:edit`` BEFORE cancelling
    # the workflow or mutating job status — a caller who cannot see the project
    # must not be able to cancel its analysis (tenant isolation; ADR-041 phase 3.3.c).
    job = await _load_job(grpc_pool, job_id)
    await enforce_project_permission(
        request, job.project_id, feature="quality", action="edit",
    )
    # Best-effort cancel of Temporal workflow — must not block status update
    try:
        await grpc_pool.orchestrator.cancel_analysis(
            ProtoCancelAnalysis(job_id=job_id)
        )
    except Exception:
        logger.warning("Failed to cancel workflow for job %s, proceeding with status update", job_id)

    # Always update status to CANCELLED regardless of orchestrator result
    try:
        await grpc_pool.state.update_job_status(
            ProtoUpdateJob(id=job_id, status=JobStatus.CANCELLED)
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to update job status to cancelled")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to cancel analysis",
        ) from exc

    return {"job_id": job_id, "status": "cancelled"}
