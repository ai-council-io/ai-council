"""Schema for project health score endpoint."""

from __future__ import annotations

from pydantic import BaseModel, Field

_NOT_MEASURED = (
    "null when nothing measured it — neither native analysis nor a connected source's rating; "
    "the score is then built from the other dimensions"
)


class HealthScoreBreakdown(BaseModel):
    """The four ISO 25010 dimensions of the health score (source-first, ADR-040).

    Each takes the worse of the native L9 score and the external engine's rating;
    ``critical_issues`` hard-caps the overall score. A dimension is ``null`` when
    nothing measured it — it is left out of the score, never filled in.
    """

    maintainability: float | None = Field(
        ge=0.0, le=1.0,
        description=f"ISO 25010 maintainability score (0-1); {_NOT_MEASURED}",
    )
    reliability: float | None = Field(
        ge=0.0, le=1.0,
        description=f"Reliability — worse of native L9 and external rating (0-1); {_NOT_MEASURED}",
    )
    security: float | None = Field(
        ge=0.0, le=1.0,
        description=f"Security — worse of native L9 and external rating (0-1); {_NOT_MEASURED}",
    )
    structure: float | None = Field(
        ge=0.0, le=1.0,
        description=(
            "Architectural structure — cyclic-dependency penalty (0-1); null when no package "
            "depends on another, so no cycle could form"
        ),
    )
    critical_issues: int = Field(
        ge=0,
        description="Unresolved critical issues — any > 0 hard-caps the score",
    )
    critical_issues_not_current: int = Field(
        ge=0,
        description=(
            "Of the external critical issues, those whose analysis is not confirmed to be of the "
            "commit the native scores describe (another commit, or none named)"
        ),
    )


class AnalysedUnit(BaseModel):
    """One scan unit's analysis, as the external source reported it."""

    scan_unit: str = Field(description="Repository directory of a multi-repo project; empty for a single root")
    revision: str | None = Field(description="Commit the analysis was taken at; null when the source did not say")
    analyzed_at: str | None = Field(description="When the source ran the analysis (its own clock); null when unknown")
    pulled_at: str | None = Field(description="When Council read the results")


class ExternalRating(BaseModel):
    """An external source's rating of one dimension, in its own form and with its provenance."""

    source: str = Field(description="Id of the analysis source that reported it")
    rating: str | None = Field(description="The source's letter, A (best) to E (worst)")
    value: float = Field(ge=0.0, le=1.0, description="The letter on the 0-1 scale the fusion uses (A=1 … E=0)")
    revision: str | None = Field(description="Commit of the analysis; null for several units or when unknown")
    analyzed_at: str | None = Field(description="Oldest analysis date across units")
    pulled_at: str | None = Field(description="Oldest pull date across units")
    current: bool | None = Field(
        description=(
            "true: every unit's analysis is of the native commit; false: one is of another commit; "
            "null: a commit is unknown on either side — never to be read as current"
        ),
    )
    units: list[AnalysedUnit]


class DimensionProvenance(BaseModel):
    """Who decided one dimension of the score, and what each side said."""

    decided_by: str | None = Field(
        description="'native', an external source id, or null when nothing measured the dimension",
    )
    native: float | None = Field(description="The native analysis's own value (0-1); null when not measured")
    external: ExternalRating | None


class HealthProvenance(BaseModel):
    maintainability: DimensionProvenance
    reliability: DimensionProvenance
    security: DimensionProvenance
    structure: DimensionProvenance


class HealthScoreResponse(BaseModel):
    """Aggregated project health score."""

    score: float | None = Field(
        ge=0.0, le=10.0,
        description="Overall health score 0.0 - 10.0 over the measured dimensions; null when none was",
    )
    color: str | None = Field(
        description="green (>= 7.0), yellow (>= 4.0), red (< 4.0); null when there is no score",
    )
    breakdown: HealthScoreBreakdown
    provenance: HealthProvenance
