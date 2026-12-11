"""Thin proxy for per-file re-analysis (analysis-worker)."""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, HTTPException, status

from api_gateway.config import settings
from api_gateway.schemas.reanalyze import ReanalyzeFileRequest, ReanalyzeFileResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["reanalyze"])


@router.post(
    "/{project_id}/reanalyze-file",
    response_model=ReanalyzeFileResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reanalyze_file(
    project_id: str,
    body: ReanalyzeFileRequest,
) -> ReanalyzeFileResponse:
    """Proxy to analysis-worker for per-file re-analysis (L1-L3+L6).

    Forwards the request to analysis-worker HTTP endpoint which runs the
    analysis in a background task — only while the stand's auto-reanalysis
    switch is on. The hook (`reanalyze.sh`) is this route's only product caller,
    so the switch that ignores the hook's batch on `POST /analysis` ignores this
    road too (owner, 2026-10-30): the pass re-reads the stand's own copy of the
    file, not the edit on the developer's machine, and drops every inbound edge
    of the file (knowledge/note/3d1c59002e2648268485abf0cfba5312).
    """
    if not settings.auto_reanalysis_enabled:
        logger.info(
            "Auto-reanalysis disabled — ignoring hook-triggered per-file reanalysis for project %s (%s)",
            project_id, body.file_path,
        )
        return ReanalyzeFileResponse(status="ignored", message="auto-reanalysis disabled")
    return await _forward_to_worker(project_id, body.file_path)


async def _forward_to_worker(project_id: str, file_path: str) -> ReanalyzeFileResponse:
    url = f"http://{settings.analysis_worker_url}/reanalyze"
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                url,
                json={
                    "project_id": project_id,
                    "file_path": file_path,
                },
                timeout=3.0,
            )
            resp.raise_for_status()
            data = resp.json()
            return ReanalyzeFileResponse(status=data.get("status", "accepted"))
    except httpx.ConnectError:
        logger.warning("Analysis worker unreachable at %s", url)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analysis worker is not available",
        ) from None
    except httpx.TimeoutException:
        # Worker accepted but slow — treat as accepted since it's async.
        return ReanalyzeFileResponse(status="accepted")
    except Exception:
        logger.exception("Failed to proxy reanalyze request")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to reach analysis worker",
        ) from None
