"""Tests for edge provenance resolution (EXTRACTED / INFERRED / AMBIGUOUS)."""

from __future__ import annotations

import pytest
from ai_council_shared.edge_provenance import Provenance, resolve_provenance


class TestStructuralEdges:
    """Structural edges lifted straight from the AST are ground truth."""

    @pytest.mark.parametrize(
        "edge_type",
        ["CONTAINS", "IMPORTS", "DEFINES", "HAS_METHOD", "INHERITS", "DEPENDS_ON"],
    )
    def test_structural_edge_is_extracted(self, edge_type: str) -> None:
        assert resolve_provenance(edge_type, {}) == Provenance.EXTRACTED


class TestHeuristicEdges:
    """Statistical / aggregated / membership relations are inferred."""

    @pytest.mark.parametrize(
        "edge_type",
        ["COUPLED_WITH", "BELONGS_TO", "DETECTED_IN", "CONTEXT_MAP"],
    )
    def test_heuristic_edge_is_inferred(self, edge_type: str) -> None:
        assert resolve_provenance(edge_type, {}) == Provenance.INFERRED


class TestConfidenceBands:
    """A numeric confidence overrides the per-type default."""

    def test_high_confidence_is_extracted(self) -> None:
        assert resolve_provenance("CALLS", {"confidence": 0.95}) == Provenance.EXTRACTED

    def test_mid_confidence_is_ambiguous(self) -> None:
        assert resolve_provenance("CALLS", {"confidence": 0.7}) == Provenance.AMBIGUOUS

    def test_low_confidence_is_inferred(self) -> None:
        assert resolve_provenance("CALLS", {"confidence": 0.3}) == Provenance.INFERRED

    def test_definite_mapping_is_extracted(self) -> None:
        # MAPS_TO carries confidence=1.0 for an unambiguous ORM→table mapping.
        assert resolve_provenance("MAPS_TO", {"confidence": 1.0}) == Provenance.EXTRACTED


class TestExplicitOverride:
    """An edge may pin its own provenance; that always wins."""

    def test_explicit_provenance_wins_over_type_default(self) -> None:
        # COUPLED_WITH defaults to INFERRED, but an explicit tag is honored.
        assert (
            resolve_provenance("COUPLED_WITH", {"provenance": "AMBIGUOUS"})
            == Provenance.AMBIGUOUS
        )

    def test_explicit_provenance_wins_over_confidence(self) -> None:
        assert (
            resolve_provenance("CALLS", {"confidence": 0.95, "provenance": "INFERRED"})
            == Provenance.INFERRED
        )

    def test_invalid_explicit_provenance_is_ignored(self) -> None:
        assert resolve_provenance("CONTAINS", {"provenance": "garbage"}) == Provenance.EXTRACTED


class TestUnknownEdge:
    """An unregistered edge type is conservatively marked inferred, not ground truth."""

    def test_unknown_edge_defaults_to_inferred(self) -> None:
        assert resolve_provenance("SOME_FUTURE_EDGE", {}) == Provenance.INFERRED
