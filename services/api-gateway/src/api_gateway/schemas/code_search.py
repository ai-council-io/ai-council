"""Schemas for code search (grep-like search in source files)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CodeSearchMatch(BaseModel):
    """A single match in a source file."""

    file_path: str
    line_number: int
    line_content: str
    context: list[str] = Field(default_factory=list)


class CodeSearchFileCap(BaseModel):
    """A file whose matches were suppressed by max_matches_per_file."""

    file_path: str
    total_matches: int
    shown_matches: int


class CodeSearchResponse(BaseModel):
    """Response from code search endpoint."""

    matches: list[CodeSearchMatch] = Field(default_factory=list)
    total: int = 0
    query: str = ""
    truncated: bool = False
    # "" / "limit" / "max_files" / "max_bytes" / "max_walltime"; lets the
    # caller distinguish "results capped at limit, raise it" from "search
    # bailed out because the project was too large".
    truncation_reason: str = ""
    capped_files: list[CodeSearchFileCap] = Field(default_factory=list)


class ResolveLocationResponse(BaseModel):
    """Resolved entity for a file path + line number."""

    fqn: str | None = None
    name: str | None = None
    node_type: str | None = None
