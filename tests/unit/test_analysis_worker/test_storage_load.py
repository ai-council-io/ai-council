"""Tests for layer loading from Neo4j (reverse of store_layer_results)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_plugins.context import AnalysisResult, Language
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.graph_query import query_rows
from analysis_worker import storage
from analysis_worker.storage import (
    LAYER_DEPENDENCIES,
    LAYER_LOAD_CONFIG,
    _load_edges,
    _load_metadata,
    _load_nodes,
    _parse_stored_properties,
    get_missing_dependencies,
    load_layer_result,
    stringify_properties,
)

from tests.graph_query_doubles import keyset_page, query_reply

# ---------------------------------------------------------------------------
# _parse_stored_properties
# ---------------------------------------------------------------------------


class TestParseStoredProperties:
    """Verify string→native type coercion."""

    def test_int_conversion(self) -> None:
        assert _parse_stored_properties({"count": "42"}) == {"count": 42}

    def test_float_conversion(self) -> None:
        assert _parse_stored_properties({"score": "3.14"}) == {"score": 3.14}

    def test_bool_true(self) -> None:
        assert _parse_stored_properties({"active": "true"}) == {"active": True}

    def test_bool_false(self) -> None:
        assert _parse_stored_properties({"active": "false"}) == {"active": False}

    def test_json_list(self) -> None:
        assert _parse_stored_properties({"items": "[1, 2, 3]"}) == {"items": [1, 2, 3]}

    def test_json_dict(self) -> None:
        assert _parse_stored_properties({"data": '{"a": 1}'}) == {"data": {"a": 1}}

    def test_json_string(self) -> None:
        assert _parse_stored_properties({"tag": '"hello"'}) == {"tag": "hello"}

    def test_plain_string(self) -> None:
        assert _parse_stored_properties({"name": "hello"}) == {"name": "hello"}

    def test_project_id_skipped(self) -> None:
        result = _parse_stored_properties({"project_id": "proj-1", "name": "foo"})
        assert "project_id" not in result
        assert result == {"name": "foo"}

    def test_invalid_json_fallback(self) -> None:
        result = _parse_stored_properties({"val": "[not json"})
        assert result == {"val": "[not json"}

    def test_non_string_passthrough(self) -> None:
        """Non-string values (shouldn't happen but defensive) pass through."""
        result = _parse_stored_properties({"count": 42})  # type: ignore[dict-item]
        assert result == {"count": 42}

    def test_empty_string(self) -> None:
        assert _parse_stored_properties({"val": ""}) == {"val": ""}


class TestStringifyParseRoundtrip:
    """Verify that stringify → parse ≈ identity for typical properties."""

    @pytest.mark.parametrize(
        "original",
        [
            {"name": "MyClass", "lines": 42, "complexity": 3.5, "is_abstract": True},
            {"imports": ["os", "sys"], "metadata": {"key": "value"}},
            {"score": 0, "empty_list": [], "nested": {"a": [1, 2]}},
        ],
        ids=["scalar_mix", "collections", "edge_cases"],
    )
    def test_roundtrip(self, original: dict) -> None:
        stringified = stringify_properties(original)
        restored = _parse_stored_properties(stringified)
        assert restored == original


# ---------------------------------------------------------------------------
# get_missing_dependencies
# ---------------------------------------------------------------------------


class TestGetMissingDependencies:
    """Verify dependency resolution logic."""

    def test_single_downstream_layer(self) -> None:
        missing = get_missing_dependencies(["L8_smells"])
        assert missing == {
            "L2_dependencies", "L3_metrics", "L4_architecture", "git_coupling",
        }

    def test_all_layers_no_missing(self) -> None:
        all_layers = [
            "L1_structure", "L2_dependencies", "L3_metrics",
            "L4_architecture", "L5_patterns", "L6_conventions",
            "L7_ddd", "git_coupling", "L8_smells", "L9_quality", "L10_diagrams",
        ]
        assert get_missing_dependencies(all_layers) == set()

    def test_partial_chain(self) -> None:
        missing = get_missing_dependencies(["L4_architecture"])
        assert missing == {"L1_structure", "L2_dependencies"}

    def test_layer_without_deps(self) -> None:
        # L1 has no dependencies listed
        assert get_missing_dependencies(["L1_structure"]) == set()

    def test_deps_already_running(self) -> None:
        # Running L1 + L2 — L2 depends on L1 but L1 is in the run set
        assert get_missing_dependencies(["L1_structure", "L2_dependencies"]) == set()

    def test_unknown_layer(self) -> None:
        assert get_missing_dependencies(["unknown_layer"]) == set()


# ---------------------------------------------------------------------------
# LAYER_LOAD_CONFIG coverage
# ---------------------------------------------------------------------------


class TestLayerLoadConfig:
    """Verify config entries for known layers."""

    def test_all_dependency_targets_have_config(self) -> None:
        """Every layer referenced as a dependency must have a load config."""
        all_deps = set()
        for deps in LAYER_DEPENDENCIES.values():
            all_deps.update(deps)
        for dep in all_deps:
            assert dep in LAYER_LOAD_CONFIG, f"{dep} missing from LAYER_LOAD_CONFIG"

    def test_l8_has_smell_labels(self) -> None:
        cfg = LAYER_LOAD_CONFIG["L8_smells"]
        assert "ArchSmell" in cfg.node_labels
        assert "CodeSmell" in cfg.node_labels
        assert "DETECTED_IN" in cfg.edge_types


# ---------------------------------------------------------------------------
# _load_nodes / _load_edges / _load_metadata — a page at a time (ADR-220)
# ---------------------------------------------------------------------------


class _Graph:
    """graph-service holding a layer's rows, answering each read as its Cypher would.

    The layer reads are answered page by page through `keyset_page`, the shape their Cypher has on a real
    Neo4j; every page is read on a channel of its own, so the channels opened and closed are counted.
    """

    def __init__(
        self,
        nodes: list[dict[str, Any]] | None = None,
        edges: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.nodes = nodes or []
        self.edges = edges or []
        self.metadata = metadata
        self.pages: list[int] = []

    async def query(self, request: Any, **_kw: Any) -> QueryResponse:  # noqa: ANN401
        if request.cypher == storage._LOAD_NODES_CYPHER:
            return self._page(self.nodes, "fqn", request.parameters["after"])
        if request.cypher == storage._LOAD_EDGES_CYPHER:
            return self._page(self.edges, "source_fqn", request.parameters["after"])
        return query_reply(*([{"metadata_json": json.dumps(self.metadata)}] if self.metadata else []))

    def _page(self, rows: list[dict[str, Any]], key: str, after: str) -> QueryResponse:
        reply = keyset_page(rows, key, after, storage._LAYER_PAGE_ROWS)
        self.pages.append(len(query_rows(reply)))
        return reply


@contextmanager
def _serving(graph: Any) -> Iterator[MagicMock]:  # noqa: ANN401
    """Every channel the read opens answers as *graph*; yields the `close_channel_safely` double."""
    close = AsyncMock()
    with (
        patch.object(storage, "create_stub", side_effect=lambda *_a, **_kw: (graph, MagicMock())),
        patch.object(storage, "close_channel_safely", new=close),
    ):
        yield close


def _node(fqn: str, label: str = "Class", **props: str) -> dict[str, Any]:
    return {"fqn": fqn, "label": label, "props": props}


def _edge(source: str, target: str, edge_type: str = "CALLS") -> dict[str, Any]:
    return {"source_fqn": source, "target_fqn": target, "edge_type": edge_type, "props": {"line": "7"}}


class TestLoadNodes:
    @pytest.mark.asyncio
    async def test_load_nodes_reconstructs_node_data(self) -> None:
        graph = _Graph(nodes=[_node("proj::class/MyClass", name="MyClass", lines="42", is_abstract="true")])

        with _serving(graph):
            nodes = await _load_nodes("proj", ["Class"])

        assert len(nodes) == 1
        assert nodes[0].fqn == "proj::class/MyClass"
        assert nodes[0].label == "Class"
        assert nodes[0].properties["name"] == "MyClass"
        assert nodes[0].properties["lines"] == 42
        assert nodes[0].properties["is_abstract"] is True

    @pytest.mark.asyncio
    async def test_a_layer_larger_than_a_page_arrives_whole_and_once(self) -> None:
        """Past one page the read keeps going, each page past the last key of the one before; two nodes
        sharing an fqn on the boundary arrive together, in the page that holds their key."""
        count = 2 * storage._LAYER_PAGE_ROWS + 100
        rows = [_node(f"proj::class/C{i:05d}") for i in range(count)]
        twin = rows[storage._LAYER_PAGE_ROWS - 1]["fqn"]
        rows.append(_node(twin, label="File"))
        graph = _Graph(nodes=rows)

        with _serving(graph) as close:
            nodes = await _load_nodes("proj", ["Class", "File"])

        assert sorted((n.fqn, n.label) for n in nodes) == sorted((r["fqn"], r["label"]) for r in rows), (
            "every stored node arrives exactly once"
        )
        assert graph.pages == [storage._LAYER_PAGE_ROWS + 1, storage._LAYER_PAGE_ROWS, 100], (
            f"pages of {graph.pages}: the twin rides with its key, and a short page is the last one"
        )
        assert close.await_count == len(graph.pages), "each page's channel is closed"

    @pytest.mark.asyncio
    async def test_a_page_that_does_not_move_is_refused_rather_than_read_forever(self) -> None:
        stuck = [_node(f"proj::class/C{i:05d}") for i in range(storage._LAYER_PAGE_ROWS)]

        class _Stuck:
            async def query(self, _request: Any, **_kw: Any) -> QueryResponse:  # noqa: ANN401
                return query_reply(*stuck)

        with _serving(_Stuck()), pytest.raises(RuntimeError, match="does not move past"):
            await _load_nodes("proj", ["Class"])

    @pytest.mark.asyncio
    async def test_a_page_cut_off_in_transit_is_read_again_on_a_fresh_channel(self) -> None:
        good = _Graph(nodes=[_node("proj::class/A")])
        broken = MagicMock()
        broken.query = AsyncMock(side_effect=AssertionError("Received less data than expected"))
        stubs = [broken, good]

        with (
            patch.object(storage, "create_stub", side_effect=lambda *_a, **_kw: (stubs.pop(0), MagicMock())),
            patch.object(storage, "close_channel_safely", new=AsyncMock()),
        ):
            nodes = await _load_nodes("proj", ["Class"])

        assert [n.fqn for n in nodes] == ["proj::class/A"]
        assert stubs == [], "the retry opened a channel of its own"

    @pytest.mark.asyncio
    async def test_load_nodes_empty_labels(self) -> None:
        with patch.object(storage, "create_stub") as create_stub:
            assert await _load_nodes("proj", []) == []
        create_stub.assert_not_called()


class TestLoadEdges:
    @pytest.mark.asyncio
    async def test_load_edges_reconstructs_edge_data(self) -> None:
        graph = _Graph(edges=[_edge("proj::mod/a", "proj::mod/b", "IMPORTS")])

        with _serving(graph):
            edges = await _load_edges("proj", ["IMPORTS"])

        assert len(edges) == 1
        assert edges[0].source_fqn == "proj::mod/a"
        assert edges[0].target_fqn == "proj::mod/b"
        assert edges[0].edge_type == "IMPORTS"
        assert edges[0].properties == {"line": 7}

    @pytest.mark.asyncio
    async def test_a_source_s_edges_arrive_in_one_page_even_across_its_boundary(self) -> None:
        """A source whose edges straddle the page's row count brings all of them into that page."""
        limit = storage._LAYER_PAGE_ROWS
        rows = [_edge(f"proj::fn/S{i:05d}", f"proj::fn/T{i:05d}") for i in range(limit - 3)]
        hub = "proj::fn/S99998"
        rows += [_edge(hub, f"proj::fn/T{j:05d}") for j in range(10)]
        rows += [_edge("proj::fn/S99999", "proj::fn/T00000")]
        graph = _Graph(edges=rows)

        with _serving(graph):
            edges = await _load_edges("proj", ["CALLS"])

        assert sorted((e.source_fqn, e.target_fqn) for e in edges) == sorted(
            (r["source_fqn"], r["target_fqn"]) for r in rows
        )
        assert graph.pages == [limit + 7, 1], f"pages of {graph.pages}: the hub's ten edges came together"

    @pytest.mark.asyncio
    async def test_load_edges_empty_types(self) -> None:
        with patch.object(storage, "create_stub") as create_stub:
            assert await _load_edges("proj", []) == []
        create_stub.assert_not_called()


class TestLoadMetadata:
    @pytest.mark.asyncio
    async def test_load_metadata_parses_json(self) -> None:
        metadata = {"naming_style_score": 0.85, "violations": 3}

        with _serving(_Graph(metadata=metadata)):
            result = await _load_metadata("proj", "L6_conventions")

        assert result == metadata

    @pytest.mark.asyncio
    async def test_load_metadata_empty(self) -> None:
        with _serving(_Graph()):
            result = await _load_metadata("proj", "L6_conventions")

        assert result == {}


# ---------------------------------------------------------------------------
# load_layer_result (integration of _load_nodes + _load_edges + _load_metadata)
# ---------------------------------------------------------------------------


class TestLoadLayerResult:
    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_layer(self) -> None:
        result = await load_layer_result("proj", "unknown_layer")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_no_data(self) -> None:
        """When Neo4j returns empty results, load_layer_result returns None."""
        with _serving(_Graph()):
            result = await load_layer_result("proj", "L8_smells")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_analysis_result_with_data(self) -> None:
        """When Neo4j has data, load_layer_result returns a full AnalysisResult."""
        metadata = {"architecture_smell_count": 5}
        graph = _Graph(
            nodes=[_node("proj::smell/god_class_1", "ArchSmell", smell_type="god_class", severity="high")],
            edges=[_edge("proj::smell/god_class_1", "proj::class/BigService", "DETECTED_IN")],
            metadata=metadata,
        )

        with _serving(graph):
            result = await load_layer_result("proj", "L8_smells")

        assert result is not None
        assert isinstance(result, AnalysisResult)
        assert result.layer == "L8_smells"
        assert result.language == Language.PYTHON
        assert len(result.nodes) == 1
        assert result.nodes[0].label == "ArchSmell"
        assert result.nodes[0].properties["smell_type"] == "god_class"
        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "DETECTED_IN"
        assert result.metadata == metadata
