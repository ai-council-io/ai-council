"""Schemas for find_usages endpoint."""

from __future__ import annotations

from pydantic import BaseModel, Field

from api_gateway.schemas.graph import CallCoverageItem


class UsageItem(BaseModel):
    """A single usage of a code entity."""

    fqn: str
    name: str
    node_type: str
    edge_type: str
    provenance: str = "INFERRED"
    # A call the language could not pin to one declaration is drawn to each of them (ADR-197):
    # how many there are. None on an exact edge.
    candidates: int | None = None
    file_path: str | None = None
    start_line: int | None = None


class UsagesResponse(BaseModel):
    """Response for find_usages endpoint."""

    target_fqn: str
    usages: list[UsageItem] = Field(default_factory=list)
    total: int = Field(0, description="Usage rows matching the filter before the limit")
    hidden_test_usages: int = Field(0, description="Usage rows excluded by the test filter")
    #: What a missing CALLS edge means in the target's language (ADR-158): "no caller listed" is not
    #: "nothing calls it" where call edges are not built. Empty when the target is not code.
    call_coverage: list[CallCoverageItem] = Field(default_factory=list)
