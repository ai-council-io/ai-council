from __future__ import annotations

from pydantic import BaseModel, Field

from api_gateway.schemas.jobs import CommitAtStart


class StartAnalysisRequest(BaseModel):
    """Request to start project analysis."""

    project_id: str = Field(..., description="Project UUID")
    commit_sha: str | None = Field(None, description="Commit SHA to analyze")
    layers: list[str] | None = Field(
        None,
        description="List of analysis layers (L1-L10). If None, all layers are run.",
    )
    changed_files: list[str] | None = Field(
        None,
        description="Relative file paths that changed. Enables incremental L4-L10 analysis.",
    )


class AnalysisResponse(BaseModel):
    """Response for analysis start."""

    job_id: str
    project_id: str
    status: str
    message: str | None = None


class AnalysisProgressResponse(BaseModel):
    """Response with analysis progress."""

    job_id: str
    status: str
    progress_percent: int = 0
    current_layer: str | None = None
    error_message: str | None = None
    # ISO 8601 UTC; None until the run starts / while it runs. The page's clock: a stage that runs
    # for half an hour must not look the same at its first minute and its last.
    started_at: str | None = None
    finished_at: str | None = None
    # ADR-046 (M3.2): per-repo analysed-heads snapshot ``{repo_name: sha}``
    # stamped on completion; None for legacy/zero-repo/in-progress jobs.
    repo_heads: dict[str, str] | None = None
    # What the run tells its reader that is NOT a failure (migration 073) — e.g. a knowledge
    # rebind that advanced and stopped at its budget. Never decides whether the run is shown as
    # degraded: that is ``error_message``'s job alone.
    notices: list[str] = Field(default_factory=list)
    # ADR-203: the commit each repository stood on as the run STARTED, recorded by its first
    # update after the clone — so a running or a stopped run names it too. None: not recorded.
    commits: list[CommitAtStart] | None = None
