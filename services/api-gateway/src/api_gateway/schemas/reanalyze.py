"""Schemas for per-file re-analysis endpoint."""

from __future__ import annotations

from pydantic import BaseModel


class ReanalyzeFileRequest(BaseModel):
    """Notification that a file changed."""

    file_path: str


class ReanalyzeFileResponse(BaseModel):
    """Response from per-file re-analysis.

    ``status`` "ignored" with ``message`` "auto-reanalysis disabled" is the stand's switch, in the words
    the batch road (`POST /analysis`) uses for the same decision.
    """

    status: str
    message: str = ""
    job_id: str | None = None
