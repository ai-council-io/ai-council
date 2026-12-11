"""L8 hub_dependency smell — betweenness-centrality chokepoint detection."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
)
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin


def _depends(src: str, tgt: str) -> EdgeData:
    return EdgeData(source_fqn=src, target_fqn=tgt, edge_type="DEPENDS_ON")


def _context(edges: list[EdgeData]) -> AnalysisContext:
    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp"),
        language=Language.PYTHON,
        previous_results={
            "L2_dependencies": AnalysisResult(
                layer="L2_dependencies", language=Language.PYTHON, edges=edges,
            ),
        },
    )


def _hub_smells(result: AnalysisResult) -> list:
    return [n for n in result.nodes if n.properties.get("smell_type") == "hub_dependency"]


def test_bridge_node_flagged_as_hub() -> None:
    # Two triangles joined only through 'gw' — gw is the chokepoint.
    edges = [
        _depends("a1", "a2"), _depends("a2", "a3"), _depends("a3", "a1"),
        _depends("b1", "b2"), _depends("b2", "b3"), _depends("b3", "b1"),
        _depends("a1", "gw"), _depends("gw", "b1"),
    ]
    result = SmellDetectionPlugin().detect_smells(context=_context(edges))
    assert result is not None
    hubs = _hub_smells(result)
    assert len(hubs) >= 1
    # the bridge node 'gw' must be among the detected chokepoints
    hub_targets = {
        e.target_fqn
        for e in result.edges
        if e.edge_type == "DETECTED_IN"
        and any(h.fqn == e.source_fqn for h in hubs)
    }
    assert "gw" in hub_targets
    assert all(h.properties["betweenness"] > 0.0 for h in hubs)


def test_small_graph_produces_no_hub() -> None:
    # Below l8_hub_min_nodes (5) betweenness is not meaningful.
    edges = [_depends("a", "b"), _depends("b", "c")]
    result = SmellDetectionPlugin().detect_smells(context=_context(edges))
    assert result is not None
    assert _hub_smells(result) == []


def test_flat_graph_produces_no_hub() -> None:
    # A ring: every node has identical, near-zero betweenness → no chokepoint.
    edges = [
        _depends("n1", "n2"), _depends("n2", "n3"), _depends("n3", "n4"),
        _depends("n4", "n5"), _depends("n5", "n6"), _depends("n6", "n1"),
    ]
    result = SmellDetectionPlugin().detect_smells(context=_context(edges))
    assert result is not None
    # A symmetric ring has uniform betweenness (std≈0) → no outlier → no hub.
    assert _hub_smells(result) == []
