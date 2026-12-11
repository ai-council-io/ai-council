"""Requirement coverage as graph-service reports it (KC-2.13, R-KR-45) — field for field.

The breaks are graph-service's: these views carry the lists it decided, and nothing here re-derives
them. `tests/unit/api_gateway/routes/test_requirement_coverage_crosses_the_gateway.py` reads the
generated messages and fails on a field the proto carries and a view does not.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class RequirementTestView(BaseModel):
    path: str
    test: str = Field(description='The test\'s name; "<module>" for a module\'s mark.')
    line: int = Field(description="The line of the mark, 1-based.")


class RequirementEntryView(BaseModel):
    fqn: str
    title: str
    status: str = Field(
        description="An item's status: open | done | withdrawn | unstated. Empty on a duplicate's entries.",
    )


class RequirementCoverageView(BaseModel):
    id: str = Field(description="The number the requirement's title starts with: R-KR-45.")
    fqn: str
    title: str
    status: str = Field(
        description="implemented | partially-implemented | not-implemented | withdrawn | unstated",
    )
    tests: list[RequirementTestView]
    items: list[RequirementEntryView] = Field(
        description="The tracker items whose «Requirements:» / «Требования:» line names the number.",
    )


class RequirementUnknownReferenceView(BaseModel):
    """A test naming a number no requirement carries."""

    id: str
    path: str
    test: str
    line: int


class RequirementDuplicateView(BaseModel):
    id: str
    entries: list[RequirementEntryView]


class RequirementCoverageReport(BaseModel):
    requirements: list[RequirementCoverageView]
    unknown_references: list[RequirementUnknownReferenceView]
    duplicates: list[RequirementDuplicateView]
    untested: list[str] = Field(
        description="Requirements with no test whose status asks for one (not not-implemented, not withdrawn).",
    )
    unnamed: list[str] = Field(description="Requirements no item closes (withdrawn ones excluded).")
    no_open_item: list[str] = Field(
        description="Requirements not built whole that items name, none of them open — done and withdrawn "
        "items close nothing more.",
    )
    items_without_status: list[RequirementEntryView] = Field(
        description="Items naming a requirement whose status tag says neither open nor closed; a requirement "
        "only such an item could close is not called a gap.",
    )
    tested_but_not_implemented: list[str] = Field(
        description="Marked not-implemented and tested — the status probably lags; listed, not a break.",
    )
    unreadable_files: list[str] = Field(
        description="Files whose marks could not be read — said, never counted as no marks.",
    )
    untested_unknown: str = Field(
        description="Why `untested` could not be decided — then it is empty because nothing is known; "
        "empty when every file a mark can live in was read.",
    )
    reason: str = Field(description='Why the report is empty, when it is: "no requirements".')
    items_read: int
