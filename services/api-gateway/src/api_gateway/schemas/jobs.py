from __future__ import annotations

import json

from pydantic import BaseModel, Field


class CommitAtStart(BaseModel):
    """The commit one repository stood on as an analysis run started (ADR-203)."""

    repo: str
    sha: str
    subject: str = ""
    #: ISO 8601 with the committer's offset, as git printed it.
    committed_at: str = ""


def start_commits(commits_json: str) -> list[CommitAtStart] | None:
    """``AnalysisJob.commits_json`` as both readers show it: one row per repository, by name.

    ``None`` when nothing was recorded — a job older than the column, or a run that stopped
    before its clone — so a reader says "commit not recorded" instead of reading an empty list as
    "no repositories". The JSON is state-service's own, checked as an object when it was written.
    """
    if not commits_json:
        return None
    try:
        decoded = json.loads(commits_json)
    except ValueError:
        return None
    if not isinstance(decoded, dict):
        return None
    rows = [
        CommitAtStart(
            repo=str(repo),
            sha=str(commit.get("sha") or ""),
            subject=str(commit.get("subject") or ""),
            committed_at=str(commit.get("committed_at") or ""),
        )
        for repo, commit in sorted(decoded.items())
        if isinstance(commit, dict) and commit.get("sha")
    ]
    return rows or None


class JobSummary(BaseModel):
    """Summary of an analysis job."""

    id: str
    project_id: str
    status: str
    progress: float = 0.0
    current_layer: str | None = None
    error_message: str | None = None
    # Not a failure — see ``AnalysisProgressResponse.notices``.
    notices: list[str] = Field(default_factory=list)
    started_at: str | None = None
    finished_at: str | None = None
    #: The commit each repository stood on as the run started (ADR-203); None — not recorded.
    commits: list[CommitAtStart] | None = None


class JobListResponse(BaseModel):
    """List of analysis jobs."""

    jobs: list[JobSummary] = Field(default_factory=list)
    total: int = 0
