"""A readable reason a result is in the page (AM-4.5).

The roadmap asks for `[type] Name --edge--> …` so an agent can see WHY it was led
somewhere. `format_path` already emitted the hops as separate XML elements, which is
machine-readable but makes the reader reassemble the chain in their head across six lines.
`find_usages` emitted the edge type per row and never spelled out the relationship at all.

## The explanation must not invent confidence

Every hop carries provenance: `EXTRACTED` is a link the parser saw in the source,
`INFERRED` is a heuristic guess. A chain rendered without that distinction reads as ground
truth, and an agent that follows an inferred edge believing it was extracted draws a
conclusion the graph never supported. So an inferred hop is marked in the line itself,
where the reader cannot miss it.
"""

from __future__ import annotations

from mcp_server.tools.path_explanation import explain_path, explain_usage


def _node(name: str, type_: str = "Class") -> dict[str, object]:
    return {"fqn": f"python_class/{name}", "name": name, "type": type_}


def _edge(src: str, type_: str, prov: str = "EXTRACTED") -> dict[str, object]:
    return {"source": f"python_class/{src}", "type": type_, "provenance": prov}


class TestTheChainReadsAsOneLine:
    def test_a_two_hop_path_renders_in_the_documented_shape(self) -> None:
        line = explain_path(
            [_node("A"), _node("B", "Function"), _node("C", "PythonModule")],
            [_edge("A", "CALLS"), _edge("B", "IMPORTS")],
        )
        assert line == (
            "[Class] A --CALLS--> [Function] B --IMPORTS--> [PythonModule] C"
        )

    def test_a_reversed_edge_points_the_other_way(self) -> None:
        """Direction is the difference between "A calls B" and "B calls A"."""
        line = explain_path(
            [_node("A"), _node("B")],
            [_edge("B", "CALLS")],
        )
        assert line == "[Class] A <--CALLS-- [Class] B"

    def test_a_single_node_path_is_just_that_node(self) -> None:
        assert explain_path([_node("A")], []) == "[Class] A"

    def test_an_empty_path_explains_nothing_rather_than_crashing(self) -> None:
        assert explain_path([], []) == ""

    def test_more_edges_than_nodes_does_not_run_off_the_end(self) -> None:
        """Defensive: the two lists come from separate fields of one response."""
        line = explain_path([_node("A")], [_edge("A", "CALLS"), _edge("A", "USES_TYPE")])
        assert line == "[Class] A"

    def test_a_node_without_a_type_still_renders(self) -> None:
        line = explain_path([{"fqn": "x", "name": "X"}], [])
        assert "X" in line

    def test_a_node_without_a_name_falls_back_to_its_fqn(self) -> None:
        line = explain_path([{"fqn": "python_class/ai-council.pkg.Thing", "type": "Class"}], [])
        assert "Thing" in line or "pkg.Thing" in line


class TestProvenanceIsVisible:
    def test_an_inferred_hop_is_marked(self) -> None:
        line = explain_path(
            [_node("A"), _node("B")],
            [_edge("A", "CALLS", prov="INFERRED")],
        )
        assert "INFERRED" in line or "?" in line, (
            f"a heuristic edge reads as ground truth: {line}"
        )

    def test_an_extracted_hop_is_not_cluttered_with_a_marker(self) -> None:
        """The common case stays clean; only the exception is annotated."""
        line = explain_path([_node("A"), _node("B")], [_edge("A", "CALLS")])
        assert "EXTRACTED" not in line

    def test_a_missing_provenance_is_treated_as_inferred(self) -> None:
        """Fail toward doubt: an unlabelled edge must not be promoted to ground truth."""
        line = explain_path(
            [_node("A"), _node("B")],
            [{"source": "python_class/A", "type": "CALLS"}],
        )
        assert "INFERRED" in line or "?" in line


class TestUsageExplanation:
    def test_a_usage_says_who_uses_what_and_how(self) -> None:
        line = explain_usage(
            {"name": "OrderService", "type": "Class"},
            edge_type="CALLS",
            target_name="charge",
        )
        assert line == "[Class] OrderService --CALLS--> charge"

    def test_an_inferred_usage_is_marked(self) -> None:
        line = explain_usage(
            {"name": "OrderService", "type": "Class"},
            edge_type="CALLS",
            target_name="charge",
            provenance="INFERRED",
        )
        assert "INFERRED" in line or "?" in line

    def test_a_missing_edge_type_does_not_produce_a_broken_arrow(self) -> None:
        line = explain_usage({"name": "A", "type": "Class"}, edge_type="", target_name="b")
        assert "---->" not in line
        assert "A" in line and "b" in line
