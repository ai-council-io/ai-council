"""edge_row stamps a provenance tag on every edge (central choke point)."""

from __future__ import annotations

from ai_council_plugins.context import EdgeData
from analysis_worker.storage import edge_row


def _provenance(edge: EdgeData) -> str:
    return edge_row(edge).properties["provenance"]


def test_structural_edge_stamped_extracted() -> None:
    edge = EdgeData(source_fqn="a", target_fqn="b", edge_type="DEPENDS_ON",
                    properties={"weight": 3})
    assert _provenance(edge) == "EXTRACTED"


def test_low_confidence_call_stamped_inferred() -> None:
    edge = EdgeData(source_fqn="f", target_fqn="g", edge_type="CALLS",
                    properties={"confidence": 0.3})
    assert _provenance(edge) == "INFERRED"


def test_cochange_edge_stamped_inferred() -> None:
    edge = EdgeData(source_fqn="x", target_fqn="y", edge_type="COUPLED_WITH",
                    properties={"strength": 0.8, "co_changes": 12})
    assert _provenance(edge) == "INFERRED"


def test_explicit_provenance_is_preserved() -> None:
    edge = EdgeData(source_fqn="x", target_fqn="y", edge_type="DEPENDS_ON",
                    properties={"provenance": "AMBIGUOUS"})
    assert _provenance(edge) == "AMBIGUOUS"


def test_original_properties_are_not_mutated() -> None:
    props: dict[str, object] = {"weight": 1}
    edge = EdgeData(source_fqn="a", target_fqn="b", edge_type="IMPORTS", properties=props)
    edge_row(edge)
    assert "provenance" not in props  # edge_row must copy, not mutate
