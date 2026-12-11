from __future__ import annotations

from pydantic import BaseModel, Field


class SearchResultItem(BaseModel):
    """A single search result."""

    fqn: str
    name: str
    node_type: str
    loc: int | None = None
    file_path: str | None = None
    start_line: int | None = None
    #: How the row matched: 0 the name IS the query, 1 starts with it, 2 contains the whole
    #: phrase, 3 another way; None on a label browse, which has no relevance to report.
    match_tier: int | None = None
    #: How many query terms the NAME matched, as opposed to the path.
    name_hits: int | None = None
    #: Test code (ADR-204): True or False as the graph marks it, None when the node carries no
    #: mark — unknown, not production. A mark only: search hides nothing.
    is_test: bool | None = None


class SearchResponse(BaseModel):
    """Search results response."""

    results: list[SearchResultItem] = Field(default_factory=list)
    total: int = 0
    query: str = ""


class SemanticSearchResultItem(BaseModel):
    """A single semantic search result."""

    fqn: str
    text: str
    score: float
    collection: str
    metadata: dict[str, str] = Field(default_factory=dict)
    file_path: str | None = None


class SemanticSearchResponse(BaseModel):
    """Semantic search results response."""

    results: list[SemanticSearchResultItem] = Field(default_factory=list)
    total: int = 0
    query: str = ""
