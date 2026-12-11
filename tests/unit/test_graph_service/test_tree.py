"""Unit tests for the tree reads' Cypher shape and the FQN helpers they name nodes with."""

from __future__ import annotations

from ai_council_shared.graph_labels import (
    ALL_GROUPING_LABELS,
    FILE_TREE_PARENT_LABELS,
)
from graph_service.domain import tree
from graph_service.domain.fqn import (
    extract_display_name,
    parse_fqn_type_and_path,
)


class TestExtractDisplayNameRoot:
    """Synthetic project-root Directory must render as ``/`` in the tree.

    The filesystem scanner emits one ``::directory/.`` node per project
    so the tree has a single anchor; without this branch the FQN suffix
    `.` would leak into the UI as a stray dot under the root header.
    """

    def test_synthetic_root_directory_renders_as_slash(self) -> None:
        assert extract_display_name(
            "9637f8d5-8bc6-4a85-affa-67ba596d192a::directory/.",
            "Directory",
        ) == "/"

    def test_real_directory_unchanged(self) -> None:
        assert extract_display_name(
            "proj1::directory/src/app",
            "Directory",
        ) == "src/app"


def _tree_queries() -> dict[str, str]:
    """Every Cypher the tree reads run, taken from the module rather than listed here."""
    queries = {
        name: value for name, value in vars(tree).items()
        if name.startswith("TREE_") and name.endswith("_CYPHER") and isinstance(value, str)
    }
    assert len(queries) >= 6, f"the derivation found only {sorted(queries)} — it is looking at nothing"
    return queries


class TestTreeCypherParentAllowlist:
    """The code tree descends through PHYSICAL parents only, by allowlist (ADR-161 keeps it).

    It used to be a blocklist ("any parent that is not :CodePackage or
    :CodeModule"), and every analysis layer added afterwards leaked into the
    browser: the DDD layer put ``BoundedContext``→``PythonPackage`` in the
    tree, so the user saw roots named ``ai-council-3`` whose children were
    raw dotted package FQNs, and the data layer added a ``DataSource`` root
    of tables.  These tests pin the direction of the filter in every tree
    read — a blocklist would pass a "logical labels absent" assertion today
    and fail the user the next time a layer is added.
    """

    def test_every_registry_label_is_matched_by_every_read(self) -> None:
        for name, cypher in _tree_queries().items():
            for label in FILE_TREE_PARENT_LABELS:
                assert f":{label}" in cypher, f"{name} does not admit {label}"

    def test_registry_is_the_filesystem_plus_what_files_define(self) -> None:
        assert {"Directory", "File", "Class", "Function"} == FILE_TREE_PARENT_LABELS

    def test_logical_parents_are_not_matched(self) -> None:
        logical = ("BoundedContext", "DataSource", "ArchGroup", "Aggregate",
                   "CodePackage", "CodeModule", *ALL_GROUPING_LABELS)
        for name, cypher in _tree_queries().items():
            for label in logical:
                assert f":{label}" not in cypher, f"{name} admits the logical label {label}"

    def test_filter_is_positive(self) -> None:
        """No negated label predicate — a blocklist is what regressed."""
        for name, cypher in _tree_queries().items():
            for label in FILE_TREE_PARENT_LABELS:
                assert f"NOT (up:{label}" not in cypher and f"NOT up:{label}" not in cypher, name
            assert "NOT (parent:" not in cypher, name

    def test_every_read_starts_from_the_indexed_marker(self) -> None:
        """ADR-117: the planner seeks `Entity(project_id)` / `Entity(fqn)` only through `:Entity`."""
        for name, cypher in _tree_queries().items():
            assert ":Entity" in cypher, f"{name} starts from no indexed label"


class TestParseFqnTypeAndPath:
    """Unit tests for parse_fqn_type_and_path helper."""

    def test_directory_fqn(self) -> None:
        assert parse_fqn_type_and_path("proj::directory/src/app") == ("directory", "src/app")

    def test_file_fqn(self) -> None:
        assert parse_fqn_type_and_path("proj::file/src/app.py") == ("file", "src/app.py")

    def test_python_package_fqn(self) -> None:
        assert parse_fqn_type_and_path("proj::python_package/src.app") == ("python_package", "src.app")

    def test_php_namespace_fqn(self) -> None:
        assert parse_fqn_type_and_path("proj::php_namespace/App.Http") == ("php_namespace", "App.Http")

    def test_no_project_prefix(self) -> None:
        assert parse_fqn_type_and_path("directory/src") == ("directory", "src")

    def test_no_type_prefix(self) -> None:
        assert parse_fqn_type_and_path("no_prefix") == ("", "no_prefix")

    def test_uuid_project_id(self) -> None:
        fqn = "550e8400-e29b-41d4-a716-446655440000::php_file/App.Service"
        assert parse_fqn_type_and_path(fqn) == ("php_file", "App.Service")

    def test_empty_path(self) -> None:
        assert parse_fqn_type_and_path("proj::directory/") == ("directory", "")

    def test_nested_slashes(self) -> None:
        assert parse_fqn_type_and_path("proj::file/a/b/c/d.py") == ("file", "a/b/c/d.py")


class TestRepositoryNodeType:
    """ADR-046 (M2.4): ``node_type_expr`` surfaces Repository for marked dirs."""

    def test_expression_branches_on_is_repository(self) -> None:
        from graph_service.queries.helpers import node_type_expr

        expr = node_type_expr("n")
        assert "n.is_repository" in expr
        assert "'Repository'" in expr
        # The label fallback is still present for ordinary nodes.
        assert "labels(n)" in expr
