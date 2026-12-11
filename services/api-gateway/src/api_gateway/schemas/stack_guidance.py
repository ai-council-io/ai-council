"""Schemas for stack guidance endpoint."""

from __future__ import annotations

from pydantic import BaseModel, Field


class StackGuidanceResponse(BaseModel):
    """Response containing expert guidance for the project's tech stack."""

    guidance: str = Field(description="Guide content (markdown) or empty.")
    guide_tech_name: str = Field(
        default="", description="Technology name the guide matched."
    )
    source: str = Field(
        description="Knowledge source: 'static_guide', 'llm', or 'none'."
    )
