"""Pydantic models for technology stack endpoints."""

from __future__ import annotations

from pydantic import BaseModel


class TechnologyItem(BaseModel):
    """Single detected technology."""

    name: str
    display_name: str
    category: str
    version: str
    confidence: float
    evidence: str


class StackSummary(BaseModel):
    """Grouped technology summary by category."""

    backend_frameworks: list[str]
    frontend_frameworks: list[str]
    platforms: list[str]
    databases: list[str]
    orms: list[str]
    testing: list[str]
    build_tools: list[str]
    ci_cd: list[str]
    runtime: list[str]
    libraries: list[str]


class TechnologiesResponse(BaseModel):
    """Response for GET /projects/{id}/technologies."""

    technologies: list[TechnologyItem]
    summary: StackSummary
