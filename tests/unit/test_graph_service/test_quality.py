"""Unit tests for quality domain logic (scores, fitness, conventions parsing)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.quality import (
    _parse_convention_rows,
    _parse_evidence,
    _parse_fitness_rows,
    _parse_quality_rows,
    get_quality_scores,
)

# ---------------------------------------------------------------------------
# _parse_evidence
# ---------------------------------------------------------------------------


class TestParseEvidence:
    """Parse evidence field from various Neo4j types."""

    def test_dict_passthrough(self) -> None:
        val = {"key": "value"}
        assert _parse_evidence(val) == {"key": "value"}

    def test_string_wraps_in_raw(self) -> None:
        assert _parse_evidence("some evidence text") == {"raw": "some evidence text"}

    def test_empty_string(self) -> None:
        assert _parse_evidence("") == {}

    def test_none(self) -> None:
        assert _parse_evidence(None) == {}

    def test_integer(self) -> None:
        assert _parse_evidence(42) == {}


# ---------------------------------------------------------------------------
# _parse_quality_rows
# ---------------------------------------------------------------------------


class TestParseQualityRows:
    """Convert raw quality assessment rows to dicts."""

    def test_single_row(self) -> None:
        rows: list[dict[str, Any]] = [
            {
                "attribute": "maintainability",
                "sub_attribute": "modularity",
                "score": 0.85,
                "evidence": {"details": "good"},
            },
        ]
        result = _parse_quality_rows(rows)
        assert len(result) == 1
        assert result[0]["attribute"] == "maintainability"
        assert result[0]["sub_attribute"] == "modularity"
        assert result[0]["score"] == 0.85
        assert result[0]["evidence"] == {"details": "good"}

    def test_empty_rows(self) -> None:
        assert _parse_quality_rows([]) == []

    def test_missing_fields_default(self) -> None:
        """An absent score stays absent — it does NOT become a zero.

        This assertion used to read ``== 0.0`` and was the read-side twin of the
        L9 defect: Neo4j returns NULL for a `score` the writer deliberately
        omitted (`measurable=false`), and `float_or_zero` turned "we could not
        measure this" into "we measured it and it is as bad as possible".
        """
        rows: list[dict[str, Any]] = [{}]
        result = _parse_quality_rows(rows)
        assert result[0]["attribute"] == ""
        assert result[0]["sub_attribute"] is None
        assert result[0]["score"] is None
        assert result[0]["evidence"] == {}

    def test_a_real_zero_still_arrives_as_zero(self) -> None:
        """Positive control: the fix must not make every zero disappear.

        Without this, an implementation that simply stopped reporting zeros
        would pass the assertion above.
        """
        result = _parse_quality_rows([{"attribute": "a", "score": 0.0}])
        assert result[0]["score"] == 0.0

    def test_score_as_string(self) -> None:
        rows: list[dict[str, Any]] = [{"score": "0.7"}]
        result = _parse_quality_rows(rows)
        assert result[0]["score"] == pytest.approx(0.7)


# ---------------------------------------------------------------------------
# _parse_fitness_rows
# ---------------------------------------------------------------------------


class TestParseFitnessRows:
    """Convert raw fitness function rows."""

    def test_single_row(self) -> None:
        rows: list[dict[str, Any]] = [
            {
                "name": "Max Coupling",
                "quality_attribute": "maintainability",
                "threshold": "0.5",
                "current_value": "0.3",
                "ff_status": "pass",
                "severity": "high",
            },
        ]
        functions, summary = _parse_fitness_rows(rows)
        assert len(functions) == 1
        assert functions[0]["name"] == "Max Coupling"
        assert functions[0]["status"] == "pass"
        assert summary == {"pass": 1, "warning": 0, "fail": 0, "not_measured": 0}

    def test_existing_cycle_check_names_what_its_zero_counts(self) -> None:
        functions, _ = _parse_fitness_rows([
            {"name": "No cyclic dependencies", "current_value": "0", "ff_status": "pass"},
        ])

        assert functions[0]["name"] == "Cyclic dependency findings (L8)"
        assert functions[0]["current_value"] == "0"
        assert functions[0]["status"] == "pass"

    def test_multiple_statuses(self) -> None:
        rows: list[dict[str, Any]] = [
            {"ff_status": "pass", "name": "a"},
            {"ff_status": "warning", "name": "b"},
            {"ff_status": "fail", "name": "c"},
            {"ff_status": "fail", "name": "d"},
        ]
        functions, summary = _parse_fitness_rows(rows)
        assert len(functions) == 4
        assert summary["pass"] == 1
        assert summary["warning"] == 1
        assert summary["fail"] == 2

    def test_empty_rows(self) -> None:
        functions, summary = _parse_fitness_rows([])
        assert functions == []
        assert summary == {"pass": 0, "warning": 0, "fail": 0, "not_measured": 0}

    def test_missing_fields_default(self) -> None:
        """A row with nothing in it is not a pass: no status is "not measured", no value is None."""
        rows: list[dict[str, Any]] = [{}]
        functions, summary = _parse_fitness_rows(rows)
        assert functions[0]["name"] == ""
        assert functions[0]["status"] == "not_measured"
        assert functions[0]["threshold"] == ""
        assert functions[0]["current_value"] is None
        assert functions[0]["severity"] == "medium"
        assert summary["not_measured"] == 1

    def test_a_not_measured_check_carries_no_number(self) -> None:
        """Cypher returns NULL for the absent `current_value`; `str()` of it printed "None"."""
        rows: list[dict[str, Any]] = [
            {"name": "Type hint coverage >= 80%", "ff_status": "not_measured", "current_value": None},
        ]
        functions, summary = _parse_fitness_rows(rows)
        assert functions[0]["current_value"] is None
        assert functions[0]["status"] == "not_measured"
        assert summary == {"pass": 0, "warning": 0, "fail": 0, "not_measured": 1}


# ---------------------------------------------------------------------------
# _parse_convention_rows
# ---------------------------------------------------------------------------


class TestParseConventionRows:
    """Extract convention coverage metrics."""

    def test_normal_row(self) -> None:
        rows: list[dict[str, Any]] = [
            {
                "type_hint_coverage": 0.85, "type_hint_measured": 40,
                "docstring_coverage": 0.60, "docstring_applicable": 50,
                "naming_style_score": 0.92, "naming_judged": 60,
            },
        ]
        result = _parse_convention_rows(rows)
        assert result is not None
        assert result["type_hint_coverage"] == pytest.approx(0.85)
        assert result["docstring_coverage"] == pytest.approx(0.60)
        assert result["naming_style_score"] == pytest.approx(0.92)
        assert result["type_hint_measured"] == 40

    def test_empty_rows_returns_none(self) -> None:
        assert _parse_convention_rows([]) is None

    def test_nothing_measured_stays_not_measured(self) -> None:
        """NULL from the weighted query means no package carried a measured score — not 0.0.

        This test used to assert the opposite (`None` → `0.0`): the defect written down as the
        specification, which is how a JavaScript project read "0% typed".
        """
        rows: list[dict[str, Any]] = [
            {
                "type_hint_coverage": None, "type_hint_measured": 0,
                "docstring_coverage": None, "docstring_applicable": 0,
                "naming_style_score": None, "naming_judged": 0,
            },
        ]
        result = _parse_convention_rows(rows)
        assert result is not None
        assert result["type_hint_coverage"] is None
        assert result["docstring_coverage"] is None
        assert result["naming_style_score"] is None
        assert result["type_hint_measured"] == 0

    def test_a_real_zero_stays_zero(self) -> None:
        """The control: a measured 0.0 is a verdict and must survive as one."""
        rows: list[dict[str, Any]] = [{"docstring_coverage": 0.0, "docstring_applicable": 12}]
        result = _parse_convention_rows(rows)
        assert result is not None
        assert result["docstring_coverage"] == 0.0


# ---------------------------------------------------------------------------
# get_quality_scores (async, mocked repo)
# ---------------------------------------------------------------------------


class TestGetQualityScores:
    """Integration of all parsers in get_quality_scores."""

    @pytest.mark.asyncio
    async def test_combines_all_sections(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(
            side_effect=[
                # quality scores
                [{"attribute": "reliability", "score": 0.9}],
                # fitness functions
                [{"name": "Max LOC", "ff_status": "pass"}],
                # conventions
                [{"type_hint_coverage": 0.8, "docstring_coverage": 0.5, "naming_style_score": 0.7}],
            ],
        )

        result = await get_quality_scores(repo, "proj-1")

        assert len(result["quality_scores"]) == 1
        assert result["quality_scores"][0]["attribute"] == "reliability"
        assert len(result["fitness_functions"]) == 1
        assert result["fitness_summary"]["pass"] == 1
        assert result["conventions"] is not None
        assert result["conventions"]["type_hint_coverage"] == pytest.approx(0.8)

    @pytest.mark.asyncio
    async def test_empty_results(self) -> None:
        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])

        result = await get_quality_scores(repo, "proj-1")

        assert result["quality_scores"] == []
        assert result["fitness_functions"] == []
        assert result["fitness_summary"] == {"pass": 0, "warning": 0, "fail": 0, "not_measured": 0}
        assert result["conventions"] is None
