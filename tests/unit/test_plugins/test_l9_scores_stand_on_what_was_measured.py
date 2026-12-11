"""A quality score stands on what was measured: reliability is a SHARE, and absence says so.

Measured on Keycloak, 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 4):

    reliability = clamp(1 - 0.15 * architecture_smell_count)   seven smells -> 0.0, forever
    security    = 0.5                                           a constant nothing computed

Keycloak has 814 architecture smells, and every project bigger than a teaching example had more
than seven: reliability read 0.0 on all of them, so a project with seven problems and one with
eight hundred were the same number. Security was 0.5 whatever the code did — and the health score
blended that 0.5 in as a quarter of its weight.

Reliability is now the share of PRODUCTION packages that no architecture smell names. The L8
input is PRODUCED by the real L8 plugin from a synthetic L2: the fields this reads — a smell's
`category` and its `DETECTED_IN` targets — are the ones L8 writes, not ones a fixture typed.

The same class, found on the way: modularity, testability and modifiability answered 1.0 — a
pass nobody earned — when their inputs were absent. Every TypeScript project had "perfect
modularity", because TypeScript's L2 writes dependency edges and no package with coupling.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from ai_council_plugins.context import AnalysisContext, AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin
from ai_council_plugins.l9_quality.common import (
    _build_config,
    compute_maintainability,
    compute_reliability,
    compute_security,
)

_PID = "proj"


def _pkg(name: str) -> str:
    return f"{_PID}::python_package/{name}"


def _l2(
    edges: list[tuple[str, str]],
    *,
    packages: list[str],
    tests: frozenset[str] = frozenset(),
) -> AnalysisResult:
    """An L2 result as L2 writes it: coupling counted from its own DEPENDS_ON edges, `instability`
    only where there is an edge, `is_test` where L1 marked the package."""
    afferent = dict.fromkeys(packages, 0)
    efferent = dict.fromkeys(packages, 0)
    for source, target in edges:
        efferent[source] += 1
        afferent[target] += 1
    nodes = []
    for name in packages:
        properties: dict[str, Any] = {
            "afferent_coupling": afferent[name], "efferent_coupling": efferent[name],
        }
        if afferent[name] + efferent[name]:
            properties["instability"] = round(efferent[name] / (afferent[name] + efferent[name]), 3)
        if name in tests:
            properties["is_test"] = True
        nodes.append(NodeData(fqn=_pkg(name), label="PythonPackage", properties=properties))
    return AnalysisResult(
        layer="L2_dependencies", language=Language.PYTHON, nodes=nodes,
        edges=[EdgeData(source_fqn=_pkg(s), target_fqn=_pkg(t), edge_type="DEPENDS_ON") for s, t in edges],
    )


def _analysed(tmp_path: Path, **previous: AnalysisResult) -> AnalysisContext:
    """The context L9 reads, with L8 PRODUCED by the real plugin over the given layers."""
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results=dict(previous), config={},
    )
    l8 = SmellDetectionPlugin().detect_smells(context)
    assert l8 is not None
    assert not l8.errors, l8.errors
    context.previous_results["L8_smells"] = l8
    return context


def _smells(context: AnalysisContext) -> Counter[str]:
    return Counter(n.properties["smell_type"] for n in context.previous_results["L8_smells"].nodes)


def _reliability(context: AnalysisContext) -> tuple[float | None, dict[str, Any]]:
    (node,) = compute_reliability(context, _build_config({}))
    return node.properties["score"], json.loads(node.properties["evidence"])


# ---------------------------------------------------------------------------
# Reliability: the share of production packages no architecture smell names
# ---------------------------------------------------------------------------


def test_the_score_is_the_share_of_production_packages_no_smell_names(tmp_path: Path) -> None:
    """Known answer 6/9: a god component and a two-package cycle name three of nine production
    packages; the cycle between two TEST packages is neither judged nor charged. The countdown
    this replaces gives 0.55 here (three architecture smells, the test cycle among them)."""
    feeders = [f"app.p{i}" for i in range(1, 7)]
    edges = [(f, "app.hub") for f in feeders] + [
        ("app.a", "app.b"), ("app.b", "app.a"),
        ("tests.t1", "tests.t2"), ("tests.t2", "tests.t1"),
    ]
    l2 = _l2(edges, packages=[*feeders, "app.hub", "app.a", "app.b", "tests.t1", "tests.t2"],
             tests=frozenset({"tests.t1", "tests.t2"}))
    context = _analysed(tmp_path, L2_dependencies=l2)
    assert _smells(context) == {"god_component": 1, "cyclic_dependency": 2}, (
        "the known answer rests on L8 finding exactly these"
    )

    score, evidence = _reliability(context)

    assert score == round(6 / 9, 2)
    assert (evidence["packages"], evidence["affected"]) == (9, 3)


def test_many_smells_on_a_small_share_do_not_zero_the_score(tmp_path: Path) -> None:
    """Eight god components among forty packages. The countdown reached 0.0 at the seventh smell
    and stayed there — the project with seven problems and the one with 814 were the same."""
    gods = [f"core.g{i}" for i in range(8)]
    feeders = [f"app.f{i}" for i in range(32)]
    edges = [(feeders[(g * 6 + k) % 32], god) for g, god in enumerate(gods) for k in range(6)]
    context = _analysed(tmp_path, L2_dependencies=_l2(edges, packages=[*gods, *feeders]))
    assert _smells(context) == {"god_component": 8}

    score, evidence = _reliability(context)

    assert score == 0.8
    assert evidence["affected"] == 8


def test_a_package_named_by_several_smells_is_affected_once(tmp_path: Path) -> None:
    """The hub is a god component, sits in a cycle and carries every path from its feeders to x."""
    edges = [(f"app.p{i}", "app.hub") for i in range(6)] + [("app.hub", "app.x"), ("app.x", "app.hub")]
    context = _analysed(
        tmp_path, L2_dependencies=_l2(edges, packages=[*(f"app.p{i}" for i in range(6)), "app.hub", "app.x"]),
    )
    l8 = context.previous_results["L8_smells"]
    named_hub = [e for e in l8.edges if e.edge_type == "DETECTED_IN" and e.target_fqn == _pkg("app.hub")]
    assert len(named_hub) >= 2, "the case needs one package named by more than one smell"

    score, evidence = _reliability(context)

    assert evidence["affected"] == 2  # hub and x
    assert score == 0.75


def test_packages_known_only_from_dependency_edges_are_judged(tmp_path: Path) -> None:
    """TypeScript's L2 writes DEPENDS_ON between packages and no package node at all — the
    reference project has three edges and zero nodes. The cycle detector still judges those
    packages, so reliability must too; otherwise every TypeScript project is "not measured"."""
    l2 = AnalysisResult(
        layer="L2_dependencies", language=Language.TYPESCRIPT,
        edges=[EdgeData(source_fqn=_pkg(s), target_fqn=_pkg(t), edge_type="DEPENDS_ON")
               for s, t in (("ui.a", "ui.b"), ("ui.b", "ui.a"), ("ui.c", "ui.a"))],
    )
    context = _analysed(tmp_path, L2_dependencies=l2)
    assert _smells(context) == {"cyclic_dependency": 1}

    score, evidence = _reliability(context)

    assert (evidence["packages"], evidence["affected"]) == (3, 2)
    assert score == round(1 / 3, 2)


def test_a_layer_violation_is_charged_to_the_package_it_names(tmp_path: Path) -> None:
    """L4's VIOLATES_DEPENDENCY runs between component-root PACKAGES, and L8 names the source."""
    l2 = _l2([("app.domain", "app.infra")], packages=["app.domain", "app.infra", "app.web"])
    l4 = AnalysisResult(layer="L4_architecture", language=Language.PYTHON, edges=[EdgeData(
        source_fqn=_pkg("app.domain"), target_fqn=_pkg("app.infra"), edge_type="VIOLATES_DEPENDENCY",
        properties={"source_layer": 0, "target_layer": 2, "source_name": "domain", "target_name": "infra"},
    )])
    context = _analysed(tmp_path, L2_dependencies=l2, L4_architecture=l4)
    assert _smells(context) == {"layer_violation": 1}

    score, evidence = _reliability(context)

    assert (evidence["packages"], evidence["affected"]) == (3, 1)
    assert score == round(2 / 3, 2)


def test_a_smell_that_names_no_package_is_reported_not_charged(tmp_path: Path) -> None:
    """Scattered functionality names a FILE (from change history). It cannot lower a share of
    packages without a guess about which package, so it is counted in the evidence by type."""
    files = ["a/x.py", "b/y.py", "c/z.py", "d/w.py"]
    git_coupling = AnalysisResult(layer="git_coupling", language=Language.PYTHON, edges=[
        EdgeData(source_fqn=f"{_PID}::file/{files[0]}", target_fqn=f"{_PID}::file/{other}",
                 edge_type="COUPLED_WITH")
        for other in files[1:]
    ])
    context = _analysed(
        tmp_path, L2_dependencies=_l2([("app.a", "app.b")], packages=["app.a", "app.b"]),
        git_coupling=git_coupling,
    )
    assert _smells(context) == {"scattered_functionality": 1}

    score, evidence = _reliability(context)

    assert score == 1.0
    assert evidence["unattributed"] == {"scattered_functionality": 1}


def test_the_evidence_says_what_the_number_stands_on(tmp_path: Path) -> None:
    context = _analysed(tmp_path, L2_dependencies=_l2(
        [(f"app.p{i}", "app.hub") for i in range(6)], packages=[*(f"app.p{i}" for i in range(6)), "app.hub"],
    ))

    _, evidence = _reliability(context)

    assert evidence["basis"] == "1 of 7 production packages is named by an architecture smell"


def test_without_smell_detection_reliability_is_not_measured(tmp_path: Path) -> None:
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results={"L2_dependencies": _l2([], packages=["app.a"])}, config={},
    )

    score, evidence = _reliability(context)

    assert score is None
    assert evidence["reason"]


def test_with_no_production_package_reliability_is_not_measured(tmp_path: Path) -> None:
    """Every package is test code: nothing to judge, which is not the same as nothing wrong."""
    l2 = _l2([("tests.a", "tests.b"), ("tests.b", "tests.a")], packages=["tests.a", "tests.b"],
             tests=frozenset({"tests.a", "tests.b"}))
    context = _analysed(tmp_path, L2_dependencies=l2)
    assert _smells(context)["cyclic_dependency"] == 1

    score, evidence = _reliability(context)

    assert score is None
    assert evidence["packages"] == 0
    assert evidence["in_test_code"] == 1


def test_a_namespace_l1_marks_as_test_is_not_judged(tmp_path: Path) -> None:
    """A PHP/C#/C++ namespace carries no path: only L1 knows it is declared solely in test files
    (`knowledge/note/588140877bd8491a97ee799e72e31895`). An L2 writer that forgets to re-carry
    the mark must not pull that namespace into the population."""
    fixtures = f"{_PID}::php_namespace/Shop.Fixtures"
    l1 = AnalysisResult(layer="L1_structure", language=Language.PHP, nodes=[
        NodeData(fqn=fixtures, label="PHPNamespace", properties={"is_test": True}),
    ])
    l2 = AnalysisResult(layer="L2_dependencies", language=Language.PHP, edges=[
        EdgeData(source_fqn=fixtures, target_fqn=_pkg("app.a"), edge_type="DEPENDS_ON"),
        EdgeData(source_fqn=_pkg("app.a"), target_fqn=fixtures, edge_type="DEPENDS_ON"),
        EdgeData(source_fqn=_pkg("app.b"), target_fqn=_pkg("app.a"), edge_type="DEPENDS_ON"),
    ])
    context = _analysed(tmp_path, L1_structure=l1, L2_dependencies=l2)

    score, evidence = _reliability(context)

    assert (evidence["packages"], evidence["affected"]) == (2, 1)
    assert score == 0.5


def test_a_package_the_graph_calls_test_code_is_not_judged(tmp_path: Path) -> None:
    """No mark anywhere, but the FQN is test code — `node_row` marks it in the graph by the
    same rule (`is_test_node`), and the graph's own filters leave it out. So must the score."""
    l2 = _l2([("tests.helpers", "app.a"), ("app.a", "tests.helpers")], packages=["app.a", "app.b", "tests.helpers"])
    context = _analysed(tmp_path, L2_dependencies=l2)

    score, evidence = _reliability(context)

    assert (evidence["packages"], evidence["affected"]) == (2, 1)
    assert score == 0.5


# ---------------------------------------------------------------------------
# Security: nothing native measures it, so it says so — and what would
# ---------------------------------------------------------------------------


def test_security_is_not_measured_and_says_what_would_measure_it(tmp_path: Path) -> None:
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON, previous_results={}, config={},
    )

    (node,) = compute_security(context, _build_config({}))

    assert node.properties["score"] is None
    assert node.properties["measurable"] is False
    assert "security" in json.loads(node.properties["evidence"])["reason"].lower()


# ---------------------------------------------------------------------------
# Maintainability: a sub-score without its input is absent, not a pass
# ---------------------------------------------------------------------------


def _subs(context: AnalysisContext) -> dict[str, NodeData]:
    return {n.properties["sub_attribute"]: n for n in compute_maintainability(context, _build_config({}))}


def test_maintainability_without_any_input_is_not_measured(tmp_path: Path) -> None:
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON, previous_results={}, config={},
    )

    subs = _subs(context)

    assert {name: n.properties["score"] for name, n in subs.items()} == dict.fromkeys(
        ("modularity", "modifiability", "testability", "analysability", "overall"),
    )
    assert json.loads(subs["overall"].properties["evidence"])["unmeasured"] == [
        "modularity", "modifiability", "testability", "analysability",
    ]


def test_modularity_without_package_coupling_is_not_measured(tmp_path: Path) -> None:
    """The TypeScript shape: dependency edges, no package carrying coupling. It used to average an
    empty list to 0 and score that as 'far below the threshold' — perfect modularity."""
    l2 = AnalysisResult(layer="L2_dependencies", language=Language.TYPESCRIPT, edges=[
        EdgeData(source_fqn=_pkg("ui.a"), target_fqn=_pkg("ui.b"), edge_type="DEPENDS_ON"),
    ])
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.TYPESCRIPT,
        previous_results={"L2_dependencies": l2}, config={},
    )

    assert _subs(context)["modularity"].properties["score"] is None


def test_modularity_with_package_coupling_is_measured(tmp_path: Path) -> None:
    """The control: the same function still scores a project whose packages carry coupling."""
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results={"L2_dependencies": _l2([("app.a", "app.b")], packages=["app.a", "app.b"])},
        config={},
    )

    assert _subs(context)["modularity"].properties["score"] is not None


def test_testability_without_a_measured_function_is_not_measured(tmp_path: Path) -> None:
    l3 = AnalysisResult(layer="L3_metrics", language=Language.PYTHON, nodes=[
        NodeData(fqn=f"{_PID}::python_class/app.A", label="Class", properties={"loc": 10}),
    ])
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results={"L3_metrics": l3}, config={},
    )

    assert _subs(context)["testability"].properties["score"] is None


def test_modifiability_without_l2_is_not_measured(tmp_path: Path) -> None:
    l3 = AnalysisResult(layer="L3_metrics", language=Language.PYTHON, nodes=[
        NodeData(fqn=_pkg("app.a"), label="PythonPackage", properties={"abstractness": 0.5}),
    ])
    context = AnalysisContext(
        project_id=_PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results={"L3_metrics": l3}, config={},
    )

    assert _subs(context)["modifiability"].properties["score"] is None
