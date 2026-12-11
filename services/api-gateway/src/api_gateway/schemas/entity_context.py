"""Schemas for entity context (breadcrumb, smells, patterns)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from api_gateway.schemas.contradictions import ContradictionItemSchema


class BreadcrumbItem(BaseModel):
    """Single item in entity breadcrumb chain."""

    fqn: str
    name: str
    node_type: str


class EntitySmell(BaseModel):
    """Smell affecting an entity."""

    smell_type: str
    severity: str
    description: str


class EntityPattern(BaseModel):
    """Pattern an entity participates in."""

    # The pattern's own FQN, which is also the only place its SUBJECT lives —
    # `:DetectedPattern` carries no `name` by decision (audit AF-199,
    # the graph schema, `knowledge/note/1149a495468347efa78da9a106d06e8a`). Declared here because a key
    # the producer returns must be declared at every hop, and this one was not.
    fqn: str = ""
    pattern_type: str
    confidence: float
    role: str | None = None


class EntityInfo(BaseModel):
    """Core entity information with properties."""

    fqn: str
    name: str
    node_type: str
    properties: dict[str, object] = Field(default_factory=dict)
    file_path: str | None = None
    start_line: int | None = None


class EntityChild(BaseModel):
    """A child entity (method or nested class)."""

    fqn: str
    name: str
    node_type: str
    start_line: int | None = None


class EntityDependency(BaseModel):
    """A direct dependency of an entity."""

    fqn: str
    name: str
    edge_type: str
    internal: bool = False
    file_path: str | None = None
    start_line: int | None = None
    # How many declarations a call the language could not pin to one was drawn to (ADR-197); None on
    # an exact edge. A row standing for several calls carries the fewest, and None when one is exact.
    candidates: int | None = None


class EntityConvention(BaseModel):
    """A convention that applies to an entity."""

    name: str
    description: str
    severity: str
    category: str


class EntityKnowledge(BaseModel):
    """A knowledge entry linked to an entity."""

    fqn: str
    type: str
    title: str
    content: str
    format: str = "markdown"
    #: AF-134 — the same signal, on the surface the context hook reads.
    contradictions: list[ContradictionItemSchema] = Field(default_factory=list)


class EntityContextResponse(BaseModel):
    """Contextual information for an entity."""

    entity: EntityInfo | None = None
    breadcrumb: list[BreadcrumbItem] = Field(default_factory=list)
    dependencies: list[EntityDependency] = Field(default_factory=list)
    dependents: list[EntityDependency] = Field(default_factory=list)
    children: list[EntityChild] = Field(default_factory=list)
    smells: list[EntitySmell] = Field(default_factory=list)
    patterns: list[EntityPattern] = Field(default_factory=list)
    conventions: list[EntityConvention] = Field(default_factory=list)
    knowledge: list[EntityKnowledge] = Field(default_factory=list)
    arch_group: str | None = Field(
        default=None, description="Architecture group this entity belongs to"
    )
    source_snippet: str | None = None
    source_total_lines: int = Field(
        default=0, description="Lines the entity spans in the file"
    )
    source_truncated: bool = Field(
        default=False,
        description="Snippet stops before the entity ends (caller cap or ceiling)",
    )
    source_unavailable_reason: str | None = Field(
        default=None,
        description=(
            "Why the entity's source could not be shown (a file gone from disk, parser-service "
            "not answering, no start line in the graph); null when it was shown or the entity "
            "has no file of its own"
        ),
    )
