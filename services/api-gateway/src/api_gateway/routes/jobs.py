from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import (
    ListJobsRequest,
)
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.jobs import JobListResponse, JobSummary, start_commits
from api_gateway.timestamps import timestamp_to_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["jobs"])

STATUS_NAMES = {
    0: "UNSPECIFIED",
    1: "PENDING",
    2: "RUNNING",
    3: "COMPLETED",
    4: "FAILED",
    5: "CANCELLED",
}


@router.get(
    "/{project_id}/jobs",
    response_model=JobListResponse,
)
async def list_project_jobs(
    request: Request,
    project_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    """List analysis jobs for a project."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_jobs(
            ListJobsRequest(
                project_id=project_id,
                pagination=Pagination(page=page, page_size=page_size),
            )
        )

        jobs = [
            JobSummary(
                id=job.id,
                project_id=job.project_id,
                status=STATUS_NAMES.get(job.status, str(job.status)),
                progress=job.progress,
                current_layer=job.current_layer or None,
                error_message=job.error_message or None,
                notices=list(job.notices),
                started_at=timestamp_to_iso(job.started_at),
                finished_at=timestamp_to_iso(job.finished_at),
                commits=start_commits(job.commits_json),
            ).model_dump()
            for job in resp.jobs
        ]

        total = resp.pagination.total if resp.pagination else len(jobs)

        return {
            "jobs": jobs,
            "total": total,
        }
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to list jobs for project %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
