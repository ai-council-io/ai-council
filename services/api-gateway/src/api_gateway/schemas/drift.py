"""Schemas for drift detection endpoint."""

from __future__ import annotations

from pydantic import BaseModel, Field


class DriftViolation(BaseModel):
    """A dependency violation between architectural groups."""

    source_group: str
    target_group: str
    source_layer: int | None = None
    target_layer: int | None = None
    evidence: list[str] = Field(default_factory=list)


class AllowedDependency(BaseModel):
    """An explicitly allowed dependency between architectural groups."""

    source_group: str
    target_group: str


class DriftStats(BaseModel):
    """Summary statistics for drift detection."""

    total_groups: int = 0
    total_allowed: int = 0
    total_violations: int = 0
    compliance_percentage: float = Field(
        default=100.0, ge=0.0, le=100.0,
    )


class DriftResponse(BaseModel):
    """Drift detection response with violations, allowed deps, and stats."""

    violations: list[DriftViolation]
    allowed: list[AllowedDependency]
    stats: DriftStats
