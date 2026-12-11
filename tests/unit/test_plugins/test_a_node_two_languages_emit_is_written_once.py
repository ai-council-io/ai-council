"""A node that two languages' passes both emit is one row of the merged layer result.

L1 runs once per language and each pass inventories the directories it walks, so on a project with
eight languages `Directory tests` arrived eight times in one layer result (measured on ai_council
and serena, 2026-10-01). The graph MERGEs them into one node anyway, the later row's properties
winning key by key; the merge here does the same before anything is sent, so a write carries each
node once and "fewer written than sent" keeps meaning that a sender named two entities alike.

Rows with one fqn under two labels are two nodes in the graph and stay two rows.
"""

from __future__ import annotations

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.runner import _merge_layer_results  # noqa: PLC2701


def _directory(fqn: str, **props: str) -> NodeData:
    return NodeData(fqn=fqn, label="Directory", properties={"path": fqn, **props})


def test_a_directory_both_passes_emit_is_one_row_with_the_later_properties() -> None:
    python = AnalysisResult(layer="L1_structure", language=Language.PYTHON, nodes=[
        _directory("p::directory/tests", seen_by="python", files="3"),
        _directory("p::directory/src"),
    ])
    typescript = AnalysisResult(layer="L1_structure", language=Language.TYPESCRIPT, nodes=[
        _directory("p::directory/docs"),
        _directory("p::directory/tests", seen_by="typescript"),
    ])

    merged = _merge_layer_results(
        {Language.PYTHON: python, Language.TYPESCRIPT: typescript}, "L1_structure",
    )

    assert [n.fqn for n in merged.nodes] == [
        "p::directory/tests", "p::directory/src", "p::directory/docs",
    ], "first appearance keeps its place"
    tests = merged.nodes[0]
    assert tests.properties == {"path": "p::directory/tests", "seen_by": "typescript", "files": "3"}


def test_a_key_one_language_emits_twice_stays_visible() -> None:
    # Two rows of one key from ONE pass are two entities that pass named alike: the merge folds a
    # language's row into an earlier language's once, and leaves the repeat for the sender to name.
    python = AnalysisResult(layer="L3_metrics", language=Language.PYTHON, nodes=[
        NodeData(fqn="p::f", label="Function", properties={"line": "1"}),
    ])
    typescript = AnalysisResult(layer="L3_metrics", language=Language.TYPESCRIPT, nodes=[
        NodeData(fqn="p::f", label="Function", properties={"line": "2"}),
        NodeData(fqn="p::f", label="Function", properties={"line": "3"}),
    ])

    merged = _merge_layer_results(
        {Language.PYTHON: python, Language.TYPESCRIPT: typescript}, "L3_metrics",
    )

    assert [n.properties["line"] for n in merged.nodes] == ["2", "3"]


def test_one_fqn_under_two_labels_stays_two_rows() -> None:
    python = AnalysisResult(layer="L1_structure", language=Language.PYTHON, nodes=[
        NodeData(fqn="p::x", label="PythonPackage"),
    ])
    typescript = AnalysisResult(layer="L1_structure", language=Language.TYPESCRIPT, nodes=[
        NodeData(fqn="p::x", label="TSPackage"),
    ])

    merged = _merge_layer_results(
        {Language.PYTHON: python, Language.TYPESCRIPT: typescript}, "L1_structure",
    )

    assert [(n.label, n.fqn) for n in merged.nodes] == [("PythonPackage", "p::x"), ("TSPackage", "p::x")]


def test_control_a_single_language_result_is_passed_through() -> None:
    nodes = [_directory("p::directory/a"), _directory("p::directory/b")]
    edges = [EdgeData("p::directory/a", "p::directory/b", "CONTAINS")]
    only = AnalysisResult(layer="L1_structure", language=Language.PYTHON, nodes=nodes, edges=edges)

    merged = _merge_layer_results({Language.PYTHON: only}, "L1_structure")

    assert [n.fqn for n in merged.nodes] == ["p::directory/a", "p::directory/b"]
    assert merged.edges == edges
