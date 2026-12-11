"""Schemas for metrics dashboard endpoints."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class QualityScore(BaseModel):
    """ISO 25010 quality assessment score."""

    attribute: str = Field(description="Top-level quality attribute")
    sub_attribute: str | None = Field(
        default=None,
        description="Sub-attribute (e.g. modularity, testability); `overall` for the attribute's own score",
    )
    score: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Score 0.0-1.0, or null when the sub-attribute could not be measured "
            "on this project. `evidence.unmeasured` names which inputs were missing. "
            "Null is NOT zero: a zero here is a real, terrible score."
        ),
    )
    evidence: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "What the score stands on. `basis` says what it was computed over, `reason` why there "
            "is no score, `unmeasured` which sub-attributes an overall score left out."
        ),
    )


class FitnessOffender(BaseModel):
    """One entity a counting fitness check counted, as the analysis named it."""

    fqn: str | None = Field(default=None, description="The entity, when the offender is one")
    name: str = ""
    file_path: str | None = None
    start_line: int | None = None
    detail: str = Field(default="", description="Why it counts, e.g. 'cc=23' or the smell's text")


class FitnessFunctionItem(BaseModel):
    """Fitness function evaluation result."""

    name: str
    quality_attribute: str
    threshold: str = Field(description="Threshold expression, e.g. '< 15', '>= 0.8'")
    current_value: str | None = Field(
        default=None,
        description=(
            "Current value as string, or null for a `not_measured` check — there is no number "
            "where nothing could be measured (a JavaScript project's type annotations)."
        ),
    )
    status: str = Field(description="pass | warning | fail | not_measured")
    severity: str = Field(default="medium")
    offenders: list[FitnessOffender] | None = Field(
        default=None,
        description=(
            "The first entities a counting check counted, named by the analysis that counted "
            "them; `current_value` is how many there are in all. Empty: checked, none. Null: a "
            "score check, or an analysis older than this field — nothing was recorded."
        ),
    )
    offender_kind: str | None = Field(
        default=None,
        description="The smell type the offenders are, when they are smells; null when they are not",
    )


class ConventionsSummary(BaseModel):
    """Code conventions coverage summary, each score beside the count it stands on.

    A score is null when nothing in the project could be measured for it — JavaScript cannot
    state a type — and null is NOT zero. Every score is a mean over the entities its count names,
    weighted across the project's languages.
    """

    type_hint_coverage: float | None = Field(default=None, ge=0.0, le=1.0)
    type_hint_measured: int = Field(
        default=0, ge=0, description="Functions whose annotations could be measured",
    )
    docstring_coverage: float | None = Field(default=None, ge=0.0, le=1.0)
    docstring_applicable: int = Field(
        default=0, ge=0, description="Public classes and functions asked to be documented",
    )
    naming_style_score: float | None = Field(default=None, ge=0.0, le=1.0)
    naming_judged: int = Field(default=0, ge=0, description="Classes and functions judged")


class MetricsDashboardResponse(BaseModel):
    """Combined metrics dashboard data."""

    quality_scores: list[QualityScore]
    fitness_functions: list[FitnessFunctionItem]
    fitness_summary: dict[str, int] = Field(
        default_factory=dict,
        description="Count by status: {pass: N, warning: N, fail: N, not_measured: N}",
    )
    conventions: ConventionsSummary | None = None
