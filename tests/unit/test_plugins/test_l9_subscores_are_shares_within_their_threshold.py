"""A maintainability sub-score is the SHARE of its population within the threshold, not a mean against it.

Measured on ai_council, 2026-10-21 (`knowledge/note/ae14d274093141b3b791dcc22e2041e7`):

    modifiability = clamp(1 - mean(D) / 0.3)      mean D = 0.38 over 128 packages -> 0.0, forever

A mean against a threshold saturates: once the mean crosses the threshold the score is zero
whatever the distribution under it, so "a few packages far from the main sequence" and "every
package far from it" read the same. ADR-154 already replaced that shape in reliability and
structure with a share of the population; modularity, testability and modifiability carried it
still. Every input below is chosen so the mean sits ABOVE the threshold while most of the
population sits within it — the old formula answers 0.0 there, the share answers the share.

Two multipliers went with it: modularity x0.7 for any cycle and modifiability x0.8 for any layer
violation. Cycles are what the health score's structure dimension measures and layer violations
what the "No layer violations" fitness function counts; charging them again here counted one
fact twice, with a weight nobody derived.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l9_quality.common import _build_config, compute_maintainability

_PID = "proj"


def _pkg_fqn(name: str) -> str:
    return f"{_PID}::python_package/{name}"


def _l2_package(name: str, *, ca: int, ce: int) -> NodeData:
    """A package as L2 writes it: both couplings, and `instability` only where there is an edge."""
    properties: dict[str, Any] = {"afferent_coupling": ca, "efferent_coupling": ce}
    if ca + ce:
        properties["instability"] = round(ce / (ca + ce), 3)
    return NodeData(fqn=_pkg_fqn(name), label="PythonPackage", properties=properties)


def _l3_package(name: str, *, abstractness: float) -> NodeData:
    return NodeData(fqn=_pkg_fqn(name), label="PythonPackage", properties={"abstractness": abstractness})


def _function(name: str, *, cc: int) -> NodeData:
    return NodeData(
        fqn=f"{_PID}::python_function/{name}", label="Function",
        properties={"name": name, "cyclomatic_complexity": cc},
    )


def _smell(smell_type: str) -> NodeData:
    return NodeData(
        fqn=f"{_PID}::smell/{smell_type}", label="ArchSmell",
        properties={"smell_type": smell_type, "category": "architecture"},
    )


def _context(
    tmp_path: Path,
    *,
    l2: list[NodeData] | None = None,
    l3: list[NodeData] | None = None,
    l8: list[NodeData] | None = None,
) -> AnalysisContext:
    previous: dict[str, AnalysisResult] = {}
    if l2 is not None:
        previous["L2_dependencies"] = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON, nodes=l2)
    if l3 is not None:
        previous["L3_metrics"] = AnalysisResult(layer="L3_metrics", language=Language.PYTHON, nodes=l3)
    if l8 is not None:
        previous["L8_smells"] = AnalysisResult(layer="L8_smells", language=Language.PYTHON, nodes=l8)
    return AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results=previous, config={},
    )


def _sub(context: AnalysisContext, name: str) -> tuple[float | None, dict[str, Any]]:
    node = next(
        n for n in compute_maintainability(context, _build_config({}))
        if n.properties["sub_attribute"] == name
    )
    return node.properties["score"], json.loads(node.properties["evidence"])


def _distance_packages(near: int, far: int) -> tuple[list[NodeData], list[NodeData]]:
    """`near` packages ON the main sequence (A + I = 1, D = 0.1) and `far` ones off it (D = 0.9)."""
    l2: list[NodeData] = []
    l3: list[NodeData] = []
    for index in range(near):
        name = f"near{index}"
        l2.append(_l2_package(name, ca=1, ce=1))      # I = 0.5
        l3.append(_l3_package(name, abstractness=0.4))  # D = |0.4 + 0.5 - 1| = 0.1
    for index in range(far):
        name = f"far{index}"
        l2.append(_l2_package(name, ca=1, ce=1))      # I = 0.5
        l3.append(_l3_package(name, abstractness=1.0) if index % 2 else _l3_package(name, abstractness=0.0))
    # abstractness 1.0 -> D = 0.5, 0.0 -> D = 0.5: both beyond the 0.3 threshold
    return l2, l3


# ---------------------------------------------------------------------------
# Modifiability: the share of judged packages within the distance threshold
# ---------------------------------------------------------------------------


def test_modifiability_is_the_share_of_packages_near_the_main_sequence(tmp_path: Path) -> None:
    """Six near (D = 0.1), four far (D = 0.5): mean D = 0.26 — still under 0.3 here, so the old
    formula gives 0.13 and the share gives 0.6. The two cannot agree."""
    l2, l3 = _distance_packages(near=6, far=4)

    score, evidence = _sub(_context(tmp_path, l2=l2, l3=l3), "modifiability")

    assert score == 0.6
    assert evidence["judged"] == 10
    assert evidence["within"] == 6
    assert evidence["unjudged"] == 0


def test_a_mean_above_the_threshold_does_not_zero_modifiability(tmp_path: Path) -> None:
    """The ai_council shape: most packages near, a minority far enough to lift the MEAN past the
    threshold. Two near (D = 0.1) and one at D = 1.0 (A = 1, I = 1): mean 0.4 > 0.3 -> the old
    formula answers 0.0 for a project two thirds of which sit on the main sequence."""
    l2 = [_l2_package("a", ca=1, ce=1), _l2_package("b", ca=1, ce=1), _l2_package("c", ca=0, ce=3)]
    l3 = [
        _l3_package("a", abstractness=0.4),
        _l3_package("b", abstractness=0.4),
        _l3_package("c", abstractness=1.0),
    ]

    score, evidence = _sub(_context(tmp_path, l2=l2, l3=l3), "modifiability")

    assert score == 0.67
    assert evidence["avg_distance"] == 0.4, "the mean stays in the evidence, for the reader"


def test_a_layer_violation_does_not_charge_modifiability_a_second_time(tmp_path: Path) -> None:
    l2, l3 = _distance_packages(near=3, far=1)
    clean, _ = _sub(_context(tmp_path, l2=l2, l3=l3, l8=[]), "modifiability")

    charged, evidence = _sub(
        _context(tmp_path, l2=l2, l3=l3, l8=[_smell("layer_violation")]), "modifiability",
    )

    assert clean == 0.75
    assert charged == clean, "layer violations are the 'No layer violations' fitness function's to count"
    assert "layer_violations" not in evidence


# ---------------------------------------------------------------------------
# Modularity: the share of coupled packages within BOTH coupling thresholds
# ---------------------------------------------------------------------------


def test_modularity_is_the_share_of_packages_within_both_coupling_thresholds(tmp_path: Path) -> None:
    """Four ordinary packages and one hub with Ca = 100: mean Ca = 21.6 > 10 and mean Ce = 21.6 > 15,
    so the old formula answers 0.0 for a project four fifths of which is unremarkable."""
    l2 = [_l2_package(f"p{i}", ca=2, ce=2) for i in range(4)] + [_l2_package("hub", ca=100, ce=100)]

    score, evidence = _sub(_context(tmp_path, l2=l2), "modularity")

    assert score == 0.8
    assert evidence["packages"] == 5
    assert evidence["within"] == 4


def test_a_package_over_either_threshold_is_outside(tmp_path: Path) -> None:
    """Ca at the limit is within; one over Ca, one over Ce — each fails on its own."""
    l2 = [
        _l2_package("at_limit", ca=10, ce=15),
        _l2_package("over_ca", ca=11, ce=0),
        _l2_package("over_ce", ca=0, ce=16),
        _l2_package("plain", ca=1, ce=1),
    ]

    score, _ = _sub(_context(tmp_path, l2=l2), "modularity")

    assert score == 0.5


def test_a_cycle_does_not_charge_modularity_a_second_time(tmp_path: Path) -> None:
    l2 = [_l2_package("a", ca=1, ce=1), _l2_package("b", ca=1, ce=1)]
    clean, _ = _sub(_context(tmp_path, l2=l2, l8=[]), "modularity")

    charged, evidence = _sub(_context(tmp_path, l2=l2, l8=[_smell("cyclic_dependency")]), "modularity")

    assert clean == 1.0
    assert charged == clean, "a cycle is the structure dimension's to measure"
    assert evidence["cycle_count"] == 1, "the cycle is still named for the reader"


# ---------------------------------------------------------------------------
# Testability: the share of measured functions within the complexity threshold
# ---------------------------------------------------------------------------


def test_testability_is_the_share_of_functions_within_the_complexity_threshold(tmp_path: Path) -> None:
    """Nine simple functions and one of complexity 200: mean CC = 21.8 > 15 -> the old formula
    answers 0.0 for a project nine tenths of which is trivially testable."""
    l3 = [_function(f"f{i}", cc=2) for i in range(9)] + [_function("monster", cc=200)]

    score, evidence = _sub(_context(tmp_path, l3=l3), "testability")

    assert score == 0.9
    assert evidence["functions"] == 10
    assert evidence["within"] == 9
    assert evidence["max_cc"] == 200


def test_complexity_at_the_threshold_is_within(tmp_path: Path) -> None:
    """The fitness function 'Max cyclomatic complexity < 15' reads the same constant; a function
    AT it is within, one past it is not."""
    l3 = [_function("at", cc=15), _function("past", cc=16)]

    score, _ = _sub(_context(tmp_path, l3=l3), "testability")

    assert score == 0.5


# ---------------------------------------------------------------------------
# Controls: the ends of the scale are still reachable
# ---------------------------------------------------------------------------


def test_a_population_entirely_within_scores_one(tmp_path: Path) -> None:
    l2, l3 = _distance_packages(near=3, far=0)
    l3 += [_function("f", cc=1)]
    context = _context(tmp_path, l2=l2, l3=l3)

    assert _sub(context, "modifiability")[0] == 1.0
    assert _sub(context, "modularity")[0] == 1.0
    assert _sub(context, "testability")[0] == 1.0


def test_a_population_entirely_outside_scores_zero(tmp_path: Path) -> None:
    l2 = [_l2_package("hub", ca=50, ce=50)]
    l3 = [_l3_package("hub", abstractness=1.0), _function("monster", cc=99)]
    context = _context(tmp_path, l2=l2, l3=l3)

    assert _sub(context, "modifiability")[0] == 0.0
    assert _sub(context, "modularity")[0] == 0.0
    assert _sub(context, "testability")[0] == 0.0
