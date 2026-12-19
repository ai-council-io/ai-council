"""Translate file-change notifications into queued structural analyses."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, status

from api_gateway.config import settings
from api_gateway.routes.analysis import queue_analysis
from api_gateway.schemas.reanalyze import ReanalyzeFileRequest, ReanalyzeFileResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["reanalyze"])


@router.post(
    "/{project_id}/reanalyze-file",
    response_model=ReanalyzeFileResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reanalyze_file(
    project_id: str,
    body: ReanalyzeFileRequest,
    request: Request,
) -> ReanalyzeFileResponse:
    """Queue L1–L3 and L6 with project scope, using the server's source tree."""
    if not settings.auto_reanalysis_enabled:
        logger.info(
            "Auto-reanalysis disabled — ignoring hook-triggered per-file reanalysis for project %s (%s)",
            project_id, body.file_path,
        )
        return ReanalyzeFileResponse(status="ignored", message="auto-reanalysis disabled")
    # A nonempty changed_files makes the analysis incremental and may skip L3.
    job_id = await queue_analysis(request, project_id, ["hot"], changed_files=[])
    return ReanalyzeFileResponse(status="accepted", job_id=job_id)
