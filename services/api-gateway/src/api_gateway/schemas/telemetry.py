"""Pydantic response schemas for telemetry endpoints."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SessionSummary(BaseModel):
    """Active session summary."""

    session_id: str
    project_id: str = ""
    user_id: str = ""
    client_name: str = ""
    started_at: float = 0.0
    last_activity_at: float = 0.0
    tool_calls_so_far: int = 0
    edited_files_count: int = 0


class PaginationInfo(BaseModel):
    """Pagination metadata."""

    total: int = 0
    page: int = 1
    page_size: int = 50


class SessionsListResponse(BaseModel):
    """Response for listing active sessions."""

    sessions: list[SessionSummary] = Field(default_factory=list)
    pagination: PaginationInfo = Field(default_factory=PaginationInfo)


class TimelineEntryResponse(BaseModel):
    """Single timeline entry."""

    at: float = 0.0
    kind: str = ""
    label: str = ""
    duration_ms: int = 0
    success: bool = True
    attributes: dict[str, str] = Field(default_factory=dict)


class SessionTimelineResponse(BaseModel):
    """Response for session timeline."""

    session_id: str
    entries: list[TimelineEntryResponse] = Field(default_factory=list)


class FunnelStepResponse(BaseModel):
    """Single funnel step."""

    name: str
    reached_count: int = 0
    conversion_from_previous: float = 0.0


class FunnelResponse(BaseModel):
    """Response for workflow funnel."""

    total_sessions: int = 0
    steps: list[FunnelStepResponse] = Field(default_factory=list)


class CohortStatsResponse(BaseModel):
    """Stats for a single A/B cohort."""

    cohort: str
    n: int = 0
    mean: float = 0.0
    median: float = 0.0
    ci_low: float = 0.0
    ci_high: float = 0.0


class AbComparisonResponse(BaseModel):
    """Response for A/B comparison."""

    experiment_id: str
    metric_name: str
    cohort_a: CohortStatsResponse | None = None
    cohort_b: CohortStatsResponse | None = None
    test_statistic: float = 0.0
    p_value: float = 1.0
    is_significant: bool = False
    test_method: str = "mann_whitney_u"
