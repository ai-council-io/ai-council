"""The health score is built from the dimensions that were measured — an absent one is left out.

It blended four dimensions with fixed weights and never asked whether each had been measured:

    security      L9 wrote a constant 0.5, and it went in at a quarter of the weight
    an attribute  with no row at all read as 1.0 — "no signal means no penalty"
    structure     1.0 on a project with no package dependencies at all

and a stored ABSENCE (`score` removed from the node, read back as `None`) would have crashed it:
`float(qs.get("score", 0.0))` is `float(None)` once the key is present with no value — the shape
graph-service's own reader returns since absence reaches it (ADR-151).

Now: an unmeasured dimension is `None` in the breakdown and its weight is shared out among the
measured ones; nothing measured is no score at all. The quality rows here are PRODUCED by L9 and
read back through graph-service's own parser, the way the endpoint gets them.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from ai_council_plugins.context import AnalysisContext, Language, NodeData
from ai_council_plugins.l9_quality.common import _build_config, _make_quality_node, compute_security
from ai_council_shared.graph_batch import batch_upsert_requests, decode_rows
from analysis_worker.storage import node_row
from graph_service.domain import dependencies
from graph_service.domain.health_score import _compute
from graph_service.domain.quality import _parse_quality_rows
from graph_service.graph_primitive_rpcs import _node_properties

_PID = "p1"


def _read_back(nodes: list[NodeData]) -> dict[str, Any]:
    """L9 nodes → the real write path → a node as Neo4j keeps it → graph-service's reader."""
    rows = []
    for node in nodes:
        (request,) = batch_upsert_requests(nodes=[node_row(node, _PID)])
        (sent,), _ = decode_rows(request.rows)
        written = _node_properties(sent.properties, sent.absent_properties, sent.project_id)
        stored = {k: v for k, v in written.items() if v is not None}
        rows.append({key: stored.get(key) for key in ("attribute", "sub_attribute", "score", "evidence")})
    return {"quality_scores": _parse_quality_rows(rows)}


def _overall(attribute: str, score: float | None) -> NodeData:
    return _make_quality_node(_PID, attribute, "overall", score, {})


def _security_as_l9_writes_it(tmp_path: Path) -> NodeData:
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON, previous_results={}, config={},
    )
    (node,) = compute_security(context, _build_config({}))
    return node


class _Store:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return self._rows


def _dsm(*, packages: int = 3) -> dict[str, Any]:
    """What `dependencies.get_dsm` PRODUCES for `packages` packages depending on each other in a
    chain — no cycle among them; with none, no package takes part in a dependency at all."""
    names = [f"{_PID}::python_package/p{i}" for i in range(packages)]
    rows = [{"source": a, "target": b, "weight": 1} for a, b in zip(names, names[1:], strict=False)]
    return asyncio.run(dependencies.get_dsm(_Store(rows), _PID))  # type: ignore[arg-type]


_NO_MEASURES: dict[str, Any] = {"by_source": {}, "total": 0}


def _measures(**ratings: float) -> dict[str, Any]:
    rows = [{"metric_key": key, "value": str(value)} for key, value in ratings.items()]
    return {"by_source": {"sonarqube": rows}, "total": len(rows)}


def test_an_unmeasured_dimension_is_left_out_and_its_weight_shared(tmp_path: Path) -> None:
    """Known answer: M 0.6, R 1.0, structure 1.0 over weights 0.30 + 0.25 + 0.20.

    (0.18 + 0.25 + 0.20) / 0.75 = 0.84 -> 8.4. Blending security's constant 0.5 in at 0.25, as
    the old code did, gives 7.55 -> 7.5 on the same project."""
    quality = _read_back([
        _overall("maintainability", 0.6), _overall("reliability", 1.0), _security_as_l9_writes_it(tmp_path),
    ])

    result = _compute(quality, _NO_MEASURES, _dsm(), 0)

    assert result["breakdown"]["security"] is None
    assert result["score"] == 8.4


def test_an_external_rating_measures_what_native_analysis_does_not(tmp_path: Path) -> None:
    """SonarQube's security rating B (2.0 -> 0.75) is the whole of the security dimension."""
    quality = _read_back([_overall("maintainability", 1.0), _security_as_l9_writes_it(tmp_path)])

    result = _compute(quality, _measures(security_rating=2.0), _dsm(), 0)

    assert result["breakdown"]["security"] == 0.75


def test_an_attribute_with_no_row_is_not_measured_not_perfect() -> None:
    result = _compute(_read_back([_overall("maintainability", 0.4)]), _NO_MEASURES, _dsm(), 0)

    assert result["breakdown"]["reliability"] is None
    # (0.30 * 0.4 + 0.20 * 1.0) / 0.50 = 0.64 -> 6.4; "no signal, no penalty" read 1.0 twice: 8.2
    assert result["score"] == 6.4


def test_structure_without_package_dependencies_is_not_measured() -> None:
    quality = _read_back([_overall("maintainability", 1.0)])

    no_packages = _compute(quality, _NO_MEASURES, _dsm(packages=0), 0)
    packages_no_cycles = _compute(quality, _NO_MEASURES, _dsm(), 0)

    assert no_packages["breakdown"]["structure"] is None
    assert packages_no_cycles["breakdown"]["structure"] == 1.0, "the control: no cycle among packages"


def test_nothing_measured_is_no_score_at_all() -> None:
    result = _compute({"quality_scores": []}, _NO_MEASURES, _dsm(packages=0), 0)

    assert result["score"] is None
    assert result["color"] is None
    dimensions = {
        k: v for k, v in result["breakdown"].items()
        if k not in ("critical_issues", "critical_issues_not_current")
    }
    assert dimensions == dict.fromkeys(("maintainability", "reliability", "security", "structure"))
    assert all(p["decided_by"] is None for p in result["provenance"].values()), (
        "nothing measured is decided by nobody"
    )


@pytest.mark.parametrize("measured", [True, False])
def test_a_critical_issue_caps_a_score_and_invents_none(measured: bool) -> None:
    quality = _read_back([_overall("maintainability", 1.0)]) if measured else {"quality_scores": []}

    result = _compute(quality, _NO_MEASURES, _dsm() if measured else _dsm(packages=0), 2)

    assert result["breakdown"]["critical_issues"] == 2
    if measured:
        assert result["score"] == 5.9
    else:
        assert result["score"] is None, "a cap is not a score"
