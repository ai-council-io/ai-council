"""Unit tests for the shared grouping/marker label registry."""

from __future__ import annotations

from ai_council_shared.graph_labels import (
    ALL_GROUPING_LABELS,
    BASE_ENTITY_MARKER,
    CODE_MODULE_MARKER,
    CODE_PACKAGE_MARKER,
    ENTITY_MARKER,
    FINDING_LABELS,
    FINDING_MARKER,
    MARKER_LABELS,
    MODULE_LABELS,
    PACKAGE_LABELS,
    UNIVERSAL_MARKERS,
    marker_for,
    specific_label,
)


def test_every_language_has_grouping_labels() -> None:
    # Package labels: namespace/package nodes for OO languages.
    assert {"PythonPackage", "PHPNamespace", "TSPackage",
            "CSharpNamespace", "CppNamespace"} <= PACKAGE_LABELS
    # Module/file labels: one per language (C has only CFile).
    assert {"PythonModule", "TSModule", "PHPFile",
            "CSharpFile", "CppFile", "CFile"} <= MODULE_LABELS


def test_marker_for_package_and_module() -> None:
    assert marker_for("CSharpNamespace") == CODE_PACKAGE_MARKER
    assert marker_for("CppNamespace") == CODE_PACKAGE_MARKER
    assert marker_for("CFile") == CODE_MODULE_MARKER
    assert marker_for("CSharpFile") == CODE_MODULE_MARKER
    assert marker_for("Class") is None
    assert marker_for("Function") is None


def test_package_and_module_labels_disjoint() -> None:
    assert not (PACKAGE_LABELS & MODULE_LABELS)
    assert set(ALL_GROUPING_LABELS) == PACKAGE_LABELS | MODULE_LABELS


def test_marker_labels_constant() -> None:
    # Pinned for the reader; completeness is held by the writers' gate
    # (tests/unit/test_architecture/test_every_label_a_writer_adds_is_a_marker.py), not by this.
    assert UNIVERSAL_MARKERS == ("Entity", "BaseEntity")
    assert (ENTITY_MARKER, BASE_ENTITY_MARKER) == UNIVERSAL_MARKERS
    assert MARKER_LABELS == ("Entity", "BaseEntity", "CodePackage", "CodeModule", "Finding")


class TestSpecificLabel:
    """`node_type_expr` for labels already in Python — the same registry, the same fallback.

    The label lists below are in the orders a store actually returns (by label-token id): on the
    stand a type created before ADR-185 lists `BaseEntity` LAST, and a fresh store — whose bootstrap
    creates the `BaseEntity` token before any type — lists it FIRST. Both orders are asked, so a
    reader that works by accident of one order cannot pass.
    """

    def test_the_type_is_read_past_every_marker_in_either_order(self) -> None:
        assert specific_label(["Entity", "Directory", "BaseEntity"]) == "Directory"
        assert specific_label(["Entity", "BaseEntity", "Directory"]) == "Directory"
        assert specific_label(["BaseEntity", "CodeModule", "Entity", "PythonModule"]) == "PythonModule"

    def test_a_node_of_markers_only_reads_its_telling_marker(self) -> None:
        # An external finding (M11): measured 2026-09-30, 4 808 of them on the stand read as the
        # type `BaseEntity` through node_type_expr before the marker was registered.
        assert specific_label(["Entity", "Finding", "BaseEntity"]) == "Finding"
        assert specific_label(["BaseEntity", "Entity", "Finding"]) == "Finding"

    def test_a_universal_marker_is_never_a_type(self) -> None:
        for labels in (["Entity"], ["BaseEntity", "Entity"], [], ()):
            assert specific_label(labels) is None, labels

    def test_it_reads_the_registry_at_call_time(self) -> None:
        from unittest.mock import patch

        from ai_council_shared import graph_labels

        with patch.object(graph_labels, "MARKER_LABELS", (*MARKER_LABELS, "Probe")):
            assert graph_labels.specific_label(["Probe", "Class"]) == "Class"


def test_finding_marker_for_native_smells() -> None:
    # Native smell nodes also carry the :Finding marker so cross-source queries
    # (MATCH (f:Finding)) see native smells + external findings (ADR-040).
    assert FINDING_MARKER == "Finding"
    assert frozenset({"ArchSmell", "CodeSmell"}) == FINDING_LABELS
    assert marker_for("ArchSmell") == FINDING_MARKER
    assert marker_for("CodeSmell") == FINDING_MARKER
    # Finding labels are disjoint from grouping labels.
    assert not (FINDING_LABELS & (PACKAGE_LABELS | MODULE_LABELS))


def test_graph_service_reexport_matches_shared() -> None:
    from graph_service import labels as gs_labels

    assert gs_labels.PACKAGE_LABELS == PACKAGE_LABELS
    assert gs_labels.MODULE_LABELS == MODULE_LABELS
    assert gs_labels.marker_for("PythonPackage") == CODE_PACKAGE_MARKER


def test_repository_marker_clause() -> None:
    from graph_service.repository import _marker_clause

    assert _marker_clause("CSharpNamespace") == ":CodePackage"
    assert _marker_clause("CFile") == ":CodeModule"
    assert _marker_clause("ArchSmell") == ":Finding"
    assert _marker_clause("Class") == ""
    assert _marker_clause("Entity") == ""


class TestNodeTypeExpr:
    """One expression for "the node's specific label", built from the marker registry.

    Every node carries `:Entity`, so `labels(n)[0]` is a marker as often as not — measured
    2026-09-21 on the knowledge-gaps population of `ai_council`: 63 608 of 63 608 rows came back
    as `Entity`. The expression lived only in graph-service, with its own hand-typed marker list
    and a "keep in sync" comment, so rag-service could not reach it and read `labels(n)[0]`.
    """

    def test_excludes_every_registered_marker(self) -> None:
        from ai_council_shared.graph_labels import node_type_expr

        expr = node_type_expr("n")
        for marker in MARKER_LABELS:
            assert f"'{marker}'" in expr, f"{marker} is a marker and must never be reported as a type"

    def test_the_fallback_never_reads_a_universal_marker(self) -> None:
        """The fallback is for a node of markers only (an external finding reads `Finding`);
        before `BaseEntity` joined the universal set it answered `BaseEntity` for such a node."""
        from ai_council_shared.graph_labels import node_type_expr

        expr = node_type_expr("n")
        fallback = expr[expr.index("coalesce(") :].split("][0], ", 1)[1]
        for marker in UNIVERSAL_MARKERS:
            assert f"'{marker}'" in fallback, fallback
        assert f"'{FINDING_MARKER}'" not in fallback, "a telling marker is what the fallback returns"

    def test_a_marker_added_to_the_registry_reaches_the_expression(self) -> None:
        from unittest.mock import patch

        from ai_council_shared import graph_labels

        with patch.object(graph_labels, "MARKER_LABELS", (*MARKER_LABELS, "Probe")):
            assert "'Probe'" in graph_labels.node_type_expr("n")

    def test_graph_service_uses_the_shared_expression_not_a_copy(self) -> None:
        from ai_council_shared.graph_labels import node_type_expr
        from graph_service.queries import helpers

        assert helpers.node_type_expr is node_type_expr
        assert not hasattr(helpers, "_MARKER_LABELS"), "a second marker list drifts from the registry"

    def test_rejects_what_is_not_a_variable(self) -> None:
        import pytest
        from ai_council_shared.graph_labels import node_type_expr

        with pytest.raises(ValueError, match="variable"):
            node_type_expr("n) RETURN 1 //")
