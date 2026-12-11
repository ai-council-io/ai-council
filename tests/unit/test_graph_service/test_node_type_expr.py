"""Tests for the specific-label extraction Cypher helper (M11), read against the marker registry.

The first version pinned the expression's TEXT — the marker list as typed on the day — and so held
the list ADR-185 left `BaseEntity` out of as the specification. These ask the registry instead.
"""
from __future__ import annotations

from ai_council_shared.graph_labels import FINDING_MARKER, MARKER_LABELS, UNIVERSAL_MARKERS
from graph_service.queries.helpers import node_type_expr


def _arms(expr: str) -> tuple[str, str]:
    """The specific arm and the marker fallback of the `coalesce(…)`."""
    inside = expr[expr.index("coalesce(") + len("coalesce(") :]
    specific, fallback = inside.split("][0], ", 1)
    return specific, fallback


class TestNodeTypeExpr:
    def test_prefers_non_marker_label(self) -> None:
        # The specific-label arm strips ALL markers, Finding and BaseEntity included.
        specific, _ = _arms(node_type_expr("n"))
        for marker in MARKER_LABELS:
            assert f"'{marker}'" in specific, marker

    def test_falls_back_to_marker_for_pure_marker_nodes(self) -> None:
        """External findings carry only markers — `[Entity, BaseEntity, Finding]` on a base graph;
        the expression must degrade to 'Finding', never to null/None (M11 evidence:
        <label name="None" count="1435">) and never to a universal marker."""
        _, fallback = _arms(node_type_expr("n"))
        for marker in UNIVERSAL_MARKERS:
            assert f"'{marker}'" in fallback, marker
        assert f"'{FINDING_MARKER}'" not in fallback
