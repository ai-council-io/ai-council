"""POST /reanalyze — per-file incremental re-analysis endpoint."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks
from pydantic import BaseModel

from analysis_worker.reanalyze import reanalyze_file

logger = logging.getLogger(__name__)

router = APIRouter()

# Server-side deduplication: skip if the same (project_id, file_path) is
# already being processed.  Cleared automatically when the task finishes.
_processing: set[tuple[str, str]] = set()
_processing_lock = asyncio.Lock()


class ReanalyzeRequest(BaseModel):
    """Request body for per-file re-analysis."""

    project_id: str
    file_path: str


class ReanalyzeResponse(BaseModel):
    """Response for per-file re-analysis."""

    status: str


async def _run_and_cleanup(project_id: str, file_path: str) -> None:
    """Run reanalysis and remove from processing set when done."""
    key = (project_id, file_path)
    try:
        await reanalyze_file(project_id, file_path)
    except Exception:
        logger.exception("Background reanalysis failed: %s/%s", project_id, file_path)
    finally:
        async with _processing_lock:
            _processing.discard(key)


@router.post("/reanalyze", status_code=202, response_model=ReanalyzeResponse)
async def reanalyze_endpoint(
    request: ReanalyzeRequest,
    background_tasks: BackgroundTasks,
) -> ReanalyzeResponse:
    """Trigger per-file re-analysis (L1-L3+L6) in the background.

    Returns 202 Accepted immediately.  Deduplicates concurrent requests
    for the same file.
    """
    key = (request.project_id, request.file_path)

    async with _processing_lock:
        if key in _processing:
            return ReanalyzeResponse(status="already_in_progress")
        _processing.add(key)

    background_tasks.add_task(_run_and_cleanup, request.project_id, request.file_path)
    return ReanalyzeResponse(status="accepted")
