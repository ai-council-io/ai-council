"""Pydantic schemas for NATS events."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class AnalysisStatus(StrEnum):
    """Analysis status."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AnalysisStarted(BaseModel):
    """Event: analysis.started -- project analysis has started."""

    job_id: str
    project_id: str
    layers: list[str] = Field(default_factory=list, description="Requested layers (empty = all)")
    started_at: datetime = Field(default_factory=datetime.utcnow)


class LayerCompleted(BaseModel):
    """Event: layer.completed -- analysis layer completed."""

    job_id: str
    project_id: str
    layer_name: str
    duration_seconds: float
    nodes_created: int = 0
    edges_created: int = 0
    completed_at: datetime = Field(default_factory=datetime.utcnow)


class LayerFailed(BaseModel):
    """Event: layer.failed -- analysis layer failed."""

    job_id: str
    project_id: str
    layer_name: str
    error_message: str
    failed_at: datetime = Field(default_factory=datetime.utcnow)


class AnalysisCompleted(BaseModel):
    """Event: analysis.completed -- entire analysis completed."""

    job_id: str
    project_id: str
    total_duration_seconds: float
    layers_completed: list[str]
    layers_failed: list[str] = Field(default_factory=list)
    completed_at: datetime = Field(default_factory=datetime.utcnow)


class AnalysisFailed(BaseModel):
    """Event: analysis.failed -- analysis completely failed."""

    job_id: str
    project_id: str
    error_message: str
    layers_completed: list[str] = Field(default_factory=list)
    failed_at: datetime = Field(default_factory=datetime.utcnow)
