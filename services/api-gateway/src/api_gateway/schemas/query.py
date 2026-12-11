from __future__ import annotations

from pydantic import BaseModel, Field

from api_gateway.schemas.enforcement import AskerLine


class QueryRequest(AskerLine):
    """Request for an architectural question."""

    project_id: str = Field(..., description="Project UUID")
    question: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description="Architecture question text",
    )
    use_cache: bool = Field(True, description="Use cached responses")


class SourceReference(BaseModel):
    """Reference to an answer source."""

    fqn: str | None = None
    text: str | None = None
    score: float | None = None
    source_type: str | None = None  # "graph", "vector", or "hybrid"


class DegradedSourceSchema(BaseModel):
    """One section of the retrieval that could not be read."""

    kind: str = ""
    target: str = ""
    detail: str = ""


class QueryResponse(BaseModel):
    """The evidence retrieved for a free-text question — nothing here is synthesized.

    `routing` and `model` used to be declared and were hard-coded null on every response: the
    proto carries neither. The retrieval path is stated inside `answer` instead, which is where
    both readers (the MCP renderer and the UI panel) actually look.

    `degraded` is declared here because a `response_model` that omits a field the domain
    returns DELETES it silently — the class of defect AF-117 records, already caught eating
    `deleted_at`, `deleted`, `branches` and `has_more` on other routes. It matters more on
    this one: with a relevance floor in front of the retrieval an empty answer is now
    reachable, so a dropped marker turns an outage into "the project knows nothing about it".
    """

    answer: str
    sources: list[SourceReference] = []
    degraded: list[DegradedSourceSchema] = []
