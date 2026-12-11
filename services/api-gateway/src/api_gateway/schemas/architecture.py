"""Schemas for architecture layers and patterns endpoints."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ArchGroupItem(BaseModel):
    """Architectural group (layer/module/boundary)."""

    fqn: str
    name: str
    group_type: str = Field(description="layer | module | boundary")
    layer_name: str | None = Field(
        default=None,
        description="Canonical layer: domain | application | infrastructure | presentation",
    )
    layer_order: int | None = None
    architecture_style: str | None = None
    members: list[str] = Field(default_factory=list)


class LayerViolation(BaseModel):
    """Dependency violation between architectural layers."""

    source_group: str
    target_group: str
    source_layer: int | None = None
    target_layer: int | None = None
    evidence: list[str] = Field(default_factory=list)


class DetectedPatternItem(BaseModel):
    """Detected design pattern."""

    fqn: str | None = None
    pattern_type: str
    level: str = Field(default="class", description="class | module | package")
    confidence: float = Field(ge=0.0, le=1.0)
    participants: list[dict[str, Any]] = Field(default_factory=list)


class DetectedSubsystem(BaseModel):
    """Algorithmically-detected subsystem (Leiden community, ADR-008)."""

    fqn: str
    name: str
    members: list[str] = Field(default_factory=list)


class ArchitectureResponse(BaseModel):
    """Combined architecture analysis data."""

    groups: list[ArchGroupItem]
    violations: list[LayerViolation]
    patterns: list[DetectedPatternItem]
    architecture_style: str | None = None
    subsystems: list[DetectedSubsystem] = Field(default_factory=list)


class ComponentVocabularyResponse(BaseModel):
    """The names a defect's component tag may use (ADR-234, DF-7.3) — graph-service's answer, field for field."""

    analysed: bool = Field(description="False when the project's graph holds no file and no group: no vocabulary yet")
    groups: list[str] = Field(default_factory=list, description="Architecture groups, spelled as a tag (`_` → `-`)")
    path_segments: list[str] = Field(
        default_factory=list, description="The first directory of each file inside its repository, spelled as a tag",
    )
    components: list[str] = Field(default_factory=list, description="groups and path_segments together, sorted")
