"""Tests for project health score computation in graph-service domain.

The score is an ISO 25010 composite of four dimensions (Maintainability,
Reliability, Security, Structure). Reliability/Security take the WORSE of the
native L9 score and the external engine's A-E rating; any critical issue
hard-caps the score below "green" (source-first, ADR-040).
"""

from __future__ import annotations

import asyncio
from typing import Any

from graph_service.domain import dependencies
from graph_service.domain.health_score import _compute


def _quality(maint: float = 1.0, reliability: float = 1.0, security: float = 1.0) -> dict:
    return {
        "quality_scores": [
            {"attribute": "maintainability", "sub_attribute": "overall", "score": maint},
            {"attribute": "reliability", "sub_attribute": "overall", "score": reliability},
            {"attribute": "security", "sub_attribute": "overall", "score": security},
        ],
    }


def _measures(**ratings: float) -> dict:
    """Build an external measures payload from {metric_key: rating}."""
    rows = [{"metric_key": k, "value": str(v)} for k, v in ratings.items()]
    return {"by_source": {"sonarqube": rows}, "total": len(rows)}


_NO_MEASURES: dict = {"by_source": {}, "total": 0}


class _Store:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return self._rows


def _dsm(on_a_cycle: int = 0) -> dict:
    """What `dependencies.get_dsm` PRODUCES for three packages in a chain a -> b -> c, the first
    `on_a_cycle` of them closed into a loop. Packages must be present for structure to be judged
    at all (`test_health_leaves_out_what_was_not_measured.py`); the share itself is pinned in
    `test_structure_is_the_share_of_packages_outside_cycles.py`."""
    names = ["a", "b", "c"]
    edges = list(zip(names, names[1:], strict=False))
    if on_a_cycle > 1:
        edges.append((names[on_a_cycle - 1], names[0]))
    rows = [{"source": f"p::python_package/{x}", "target": f"p::python_package/{y}", "weight": 1} for x, y in edges]
    return asyncio.run(dependencies.get_dsm(_Store(rows), "p"))  # type: ignore[arg-type]


_NO_CYCLES: dict = _dsm()


class TestCompute:
    def test_perfect_score(self) -> None:
        result = _compute(_quality(1.0, 1.0, 1.0), _NO_MEASURES, _NO_CYCLES, 0)
        assert result["score"] == 10.0
        assert result["color"] == "green"

    def test_worst_score(self) -> None:
        dsm = _dsm(on_a_cycle=3)  # every package on a cycle → structure 0
        result = _compute(_quality(0.0, 0.0, 0.0), _NO_MEASURES, dsm, 0)
        assert result["score"] == 0.0
        assert result["color"] == "red"

    def test_four_dimensions_in_breakdown(self) -> None:
        result = _compute(_quality(0.8, 0.9, 0.7), _NO_MEASURES, _NO_CYCLES, 0)
        bd = result["breakdown"]
        assert bd["maintainability"] == 0.8
        assert bd["reliability"] == 0.9
        assert bd["security"] == 0.7
        assert bd["structure"] == 1.0
        assert bd["critical_issues"] == 0

    def test_security_takes_worse_of_native_and_external_rating(self) -> None:
        # Native says security 0.5, but SonarQube rates it E (5.0 → 0.0) → 0.0.
        result = _compute(
            _quality(security=0.5), _measures(security_rating=5.0), _NO_CYCLES, 0,
        )
        assert result["breakdown"]["security"] == 0.0

    def test_maintainability_takes_worse_of_native_and_sqale_rating(self) -> None:
        # Native maintainability 0.9, but SonarQube sqale_rating D (4.0 → 0.25).
        result = _compute(
            _quality(maint=0.9), _measures(sqale_rating=4.0), _NO_CYCLES, 0,
        )
        assert result["breakdown"]["maintainability"] == 0.25

    def test_maintainability_native_when_sqale_better(self) -> None:
        # sqale_rating A (1.0 → 1.0) but native 0.6 → worse is native.
        result = _compute(
            _quality(maint=0.6), _measures(sqale_rating=1.0), _NO_CYCLES, 0,
        )
        assert result["breakdown"]["maintainability"] == 0.6

    def test_reliability_takes_worse_external_rating(self) -> None:
        # Native reliability 1.0 hidden by external C rating (3.0 → 0.5) → 0.5.
        result = _compute(
            _quality(reliability=1.0), _measures(reliability_rating=3.0), _NO_CYCLES, 0,
        )
        assert result["breakdown"]["reliability"] == 0.5

    def test_external_rating_better_than_native_keeps_native(self) -> None:
        # External A (1.0 → 1.0) but native security 0.4 → worse is native 0.4.
        result = _compute(
            _quality(security=0.4), _measures(security_rating=1.0), _NO_CYCLES, 0,
        )
        assert result["breakdown"]["security"] == 0.4

    def test_critical_issue_hard_caps_below_green(self) -> None:
        # All dimensions perfect, but one critical issue → cannot be green.
        result = _compute(_quality(1.0, 1.0, 1.0), _NO_MEASURES, _NO_CYCLES, 1)
        assert result["score"] <= 5.9
        assert result["color"] != "green"
        assert result["breakdown"]["critical_issues"] == 1

    def test_native_only_project_unaffected_by_external(self) -> None:
        # No measures, no criticals (native L8 never emits critical) → the score
        # is the pure native composite, gate never fires (optionality).
        result = _compute(_quality(0.6, 1.0, 0.5), _NO_MEASURES, _NO_CYCLES, 0)
        # 0.30*0.6 + 0.25*1.0 + 0.25*0.5 + 0.20*1.0 = 0.755 → 7.55 → 7.5
        assert result["score"] == 7.5
        assert result["breakdown"]["critical_issues"] == 0

    def test_overall_preferred_then_sub_average(self) -> None:
        quality = {
            "quality_scores": [
                {"attribute": "maintainability", "sub_attribute": "modularity", "score": 0.6},
                {"attribute": "maintainability", "sub_attribute": "testability", "score": 0.4},
            ],
        }
        result = _compute(quality, _NO_MEASURES, _NO_CYCLES, 0)
        assert result["breakdown"]["maintainability"] == 0.5  # avg, no overall

    def test_every_package_on_a_cycle_zeroes_structure(self) -> None:
        result = _compute(_quality(1.0, 1.0, 1.0), _NO_MEASURES, _dsm(on_a_cycle=3), 0)
        # structure → 0; 0.30+0.25+0.25 = 0.80 → 8.0
        assert result["score"] == 8.0
        assert result["breakdown"]["structure"] == 0.0

    def test_two_of_three_packages_on_a_cycle_leave_a_third(self) -> None:
        result = _compute(_quality(1.0, 1.0, 1.0), _NO_MEASURES, _dsm(on_a_cycle=2), 0)
        assert result["breakdown"]["structure"] == 0.333
