from __future__ import annotations

from pydantic import BaseModel, Field


class AffectedEntity(BaseModel):
    """An entity affected by an architectural smell."""

    fqn: str
    name: str


class ArchSmellItem(BaseModel):
    """A single architectural smell / code quality issue."""

    type: str
    severity: str = "medium"
    # Native category ("code" | "architecture"); the UI normalises it onto the
    # shared category axis with external findings (source-first, ADR-040).
    category: str = ""
    description: str = ""
    affected_entities: list[AffectedEntity] = Field(default_factory=list)
    file_path: str | None = None
    start_line: int | None = None
    entity_fqn: str | None = None


class SmellsResponse(BaseModel):
    """Architectural smells response — a page of problems, and what it is a page OF.

    `total` and `by_severity` are the PROJECT's, counted by graph-service over the index, not the
    page's own length: asked for the 15 worst problems of a project that has 7 125, a reader
    counting the rows it was handed reports "15 of 15". Every key graph-service returns must be
    declared here or this schema drops it silently — the convention `a field the producer
    returns must be declared at every hop to the reader`.
    """

    smells: list[ArchSmellItem] = Field(default_factory=list)
    total: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
    #: Whether these rows are the problems of the files the caller named. The reader cannot infer
    #: it: a short list means "these files are nearly clean" when true and "here is the start of
    #: the project's pile" when false.
    filtered_to_paths: bool = False
    #: How many of the named paths the graph could place, and how many it could not — an
    #: unresolved path contributes no problems, and silence about it reads as a clean file.
    paths_resolved: int = 0
    paths_unresolved: int = 0


class ProblemFeedQuery(BaseModel):
    """The reader's line for the problem feed."""

    branch: str = Field(
        "",
        description=(
            "The reader's line of development. Empty = the base. A named branch "
            "widens the answer to the base PLUS that branch's overlay, and every row "
            "says which of the two it came from in `origin`: the overlay is partial by "
            "construction, so a `base` row means the branch was not asked about it, "
            "never that it is still true there."
        ),
    )
    repo: str = Field("", description="Repository id, when the project has several")
    branch_unmeasured: bool = Field(False, description="Reader branch could not be measured")


class RiskiestProblemsQuery(ProblemFeedQuery):
    limit: int = Field(15, ge=1, le=100, description="Max problems to return")


class ProblemsByKindQuery(ProblemFeedQuery):
    """One page of problems of a single kind, with the size bounded by graph-service."""

    kind: str = Field(..., description="Problem kind: a smell_type or a rule_id")
    offset: int = Field(0, ge=0, description="How many problems of the kind to skip, worst first")
    limit: int = Field(
        0, ge=0, description="The most problems to return; 0 takes graph-service's default page",
    )
