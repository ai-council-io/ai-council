"""Tests for analysis_worker.serialization module."""

from __future__ import annotations

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from analysis_worker.serialization import (
    serialize_edge,
    serialize_node,
    serialize_results,
    stringify_properties,
)

# --- stringify_properties ---

class TestStringifyProperties:
    def test_str_passthrough(self) -> None:
        assert stringify_properties({"name": "foo"}) == {"name": "foo"}

    def test_int_to_str(self) -> None:
        assert stringify_properties({"loc": 42}) == {"loc": "42"}

    def test_float_to_str(self) -> None:
        assert stringify_properties({"score": 0.85}) == {"score": "0.85"}

    def test_bool_to_json(self) -> None:
        result = stringify_properties({"is_abstract": True})
        assert result == {"is_abstract": "true"}

    def test_list_to_json(self) -> None:
        result = stringify_properties({"tags": ["a", "b"]})
        assert result == {"tags": '["a", "b"]'}

    def test_dict_to_json(self) -> None:
        result = stringify_properties({"meta": {"key": "val"}})
        assert result == {"meta": '{"key": "val"}'}

    def test_empty_dict(self) -> None:
        assert stringify_properties({}) == {}

    def test_mixed_types(self) -> None:
        result = stringify_properties({
            "name": "foo",
            "loc": 100,
            "score": 0.5,
            "active": False,
        })
        assert result == {
            "name": "foo",
            "loc": "100",
            "score": "0.5",
            "active": "false",
        }


# --- serialize_node ---

class TestSerializeNode:
    def test_basic_node(self) -> None:
        node = NodeData(fqn="proj::pkg", label="PythonPackage", properties={"loc": 100})
        result = serialize_node(node)
        assert result == {
            "fqn": "proj::pkg",
            "label": "PythonPackage",
            "properties": {"loc": 100},
        }

    def test_node_empty_properties(self) -> None:
        node = NodeData(fqn="proj::mod", label="PythonModule")
        result = serialize_node(node)
        assert result["properties"] == {}

    def test_node_preserves_all_property_types(self) -> None:
        node = NodeData(
            fqn="proj::cls",
            label="Class",
            properties={"name": "Foo", "loc": 50, "is_abstract": True},
        )
        result = serialize_node(node)
        assert result["properties"]["is_abstract"] is True


# --- serialize_edge ---

class TestSerializeEdge:
    def test_basic_edge(self) -> None:
        edge = EdgeData(
            source_fqn="proj::a",
            target_fqn="proj::b",
            edge_type="IMPORTS",
            properties={"weight": 3},
        )
        result = serialize_edge(edge)
        assert result == {
            "source_fqn": "proj::a",
            "target_fqn": "proj::b",
            "edge_type": "IMPORTS",
            "properties": {"weight": 3},
        }

    def test_edge_empty_properties(self) -> None:
        edge = EdgeData(
            source_fqn="proj::a",
            target_fqn="proj::b",
            edge_type="DEPENDS_ON",
        )
        result = serialize_edge(edge)
        assert result["properties"] == {}


# --- serialize_results ---

class TestSerializeResults:
    def test_empty_results(self) -> None:
        result = serialize_results({})
        assert result == {
            "nodes": [],
            "edges": [],
            "layers_completed": [],
            "errors": [],
            "metadata": {},
        }

    def test_single_layer(self) -> None:
        results: dict[str, AnalysisResult] = {
            "L1_structure": AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
                nodes=[NodeData(fqn="p::a", label="PythonPackage")],
                edges=[EdgeData("p::a", "p::b", "CONTAINS")],
                metadata={"file_count": 5},
            ),
        }
        result = serialize_results(results)
        assert result["layers_completed"] == ["L1_structure"]
        assert len(result["nodes"]) == 1
        assert len(result["edges"]) == 1
        assert result["metadata"]["L1_structure"] == {"file_count": 5}
        assert result["errors"] == []

    def test_multiple_layers(self) -> None:
        results: dict[str, AnalysisResult] = {
            "L1_structure": AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
                nodes=[NodeData("p::a", "PythonPackage")],
                edges=[],
            ),
            "L2_dependencies": AnalysisResult(
                layer="L2_dependencies",
                language=Language.PYTHON,
                nodes=[],
                edges=[EdgeData("p::a", "p::b", "IMPORTS")],
            ),
        }
        result = serialize_results(results)
        assert len(result["layers_completed"]) == 2
        assert len(result["nodes"]) == 1
        assert len(result["edges"]) == 1

    def test_errors_collected(self) -> None:
        results: dict[str, AnalysisResult] = {
            "L1_structure": AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
                errors=["parse error"],
            ),
            "L3_metrics": AnalysisResult(
                layer="L3_metrics",
                language=Language.PYTHON,
                errors=["metric error"],
            ),
        }
        result = serialize_results(results)
        assert result["errors"] == ["parse error", "metric error"]

    def test_metadata_per_layer(self) -> None:
        results: dict[str, AnalysisResult] = {
            "L1_structure": AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
                metadata={"file_count": 5},
            ),
            "L3_metrics": AnalysisResult(
                layer="L3_metrics",
                language=Language.PYTHON,
                metadata={"avg_cc": 2.5},
            ),
        }
        result = serialize_results(results)
        assert "L1_structure" in result["metadata"]
        assert "L3_metrics" in result["metadata"]

    def test_empty_metadata_not_included(self) -> None:
        results: dict[str, AnalysisResult] = {
            "L1_structure": AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
            ),
        }
        result = serialize_results(results)
        assert "L1_structure" not in result["metadata"]
