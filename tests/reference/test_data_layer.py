"""Reference tests for Data Layer (FR-21) across all 3 bookshop projects."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

PYTHON_PROJECT = Path(__file__).parent / "projects" / "python_clean_arch"
PHP_PROJECT = Path(__file__).parent / "projects" / "php_clean_arch"
TS_PROJECT = Path(__file__).parent / "projects" / "ts_clean_arch"


class TestPythonDataLayer:
    def setup_method(self) -> None:
        self.results = run_analysis(PYTHON_PROJECT, "bookshop", ["python"])
        dl = self.results.get("data_layer")
        # Narrow once at setup so per-test field access stays terse.
        # `test_data_layer_exists` below still pins the contract that
        # the analyzer must produce a `data_layer` result for the fixture.
        assert dl is not None
        self.dl = dl

    def test_data_layer_exists(self) -> None:
        assert self.dl is not None

    def test_table_count(self) -> None:
        assert self.dl.metadata["table_count"] == 3

    def test_table_names(self) -> None:
        assert set(self.dl.metadata["table_names"]) == {"users", "books", "orders"}

    def test_orm_type(self) -> None:
        assert "sqlalchemy" in self.dl.metadata["orm_types"]

    def test_datasource_node(self) -> None:
        ds = [n for n in self.dl.nodes if n.label == "DataSource"]
        assert len(ds) == 1

    def test_table_nodes(self) -> None:
        tables = [n for n in self.dl.nodes if n.label == "Table"]
        assert len(tables) == 3
        names = {t.properties["name"] for t in tables}
        assert names == {"users", "books", "orders"}

    def test_column_nodes(self) -> None:
        columns = [n for n in self.dl.nodes if n.label == "Column"]
        # users: id, name, email; books: id, title, author, price; orders: id, user_id
        assert len(columns) >= 9

    def test_maps_to_edges(self) -> None:
        maps_to = [e for e in self.dl.edges if e.edge_type == "MAPS_TO"]
        assert len(maps_to) == 3
        for e in maps_to:
            assert e.properties["orm"] == "sqlalchemy"
            assert e.properties["confidence"] == 1.0

    def test_references_edge(self) -> None:
        refs = [e for e in self.dl.edges if e.edge_type == "REFERENCES"]
        assert len(refs) == 1
        assert "orders" in refs[0].source_fqn
        assert "users" in refs[0].target_fqn

    def test_has_column_edges(self) -> None:
        has_col = [e for e in self.dl.edges if e.edge_type == "HAS_COLUMN"]
        assert len(has_col) >= 9

    def test_contains_edges(self) -> None:
        contains = [e for e in self.dl.edges if e.edge_type == "CONTAINS" and "datasource" in e.source_fqn]
        assert len(contains) == 3


class TestPHPDataLayer:
    def setup_method(self) -> None:
        self.results = run_analysis(PHP_PROJECT, "bookshop_php", ["php"])
        dl = self.results.get("data_layer")
        assert dl is not None
        self.dl = dl

    def test_data_layer_exists(self) -> None:
        assert self.dl is not None

    def test_table_count(self) -> None:
        assert self.dl.metadata["table_count"] == 3

    def test_table_names(self) -> None:
        assert set(self.dl.metadata["table_names"]) == {"users", "books", "orders"}

    def test_orm_type(self) -> None:
        assert "doctrine" in self.dl.metadata["orm_types"]

    def test_maps_to_edges(self) -> None:
        maps_to = [e for e in self.dl.edges if e.edge_type == "MAPS_TO"]
        assert len(maps_to) == 3

    def test_foreign_key_reference(self) -> None:
        refs = [e for e in self.dl.edges if e.edge_type == "REFERENCES"]
        assert len(refs) == 1
        assert "orders" in refs[0].source_fqn
        assert "user" in refs[0].target_fqn


class TestTSDataLayer:
    def setup_method(self) -> None:
        self.results = run_analysis(TS_PROJECT, "bookshop_ts", ["typescript"])
        dl = self.results.get("data_layer")
        assert dl is not None
        self.dl = dl

    def test_data_layer_exists(self) -> None:
        assert self.dl is not None

    def test_table_count(self) -> None:
        assert self.dl.metadata["table_count"] == 3

    def test_table_names(self) -> None:
        assert set(self.dl.metadata["table_names"]) == {"user", "book", "order"}

    def test_orm_type(self) -> None:
        assert "prisma" in self.dl.metadata["orm_types"]

    def test_maps_to_edges(self) -> None:
        maps_to = [e for e in self.dl.edges if e.edge_type == "MAPS_TO"]
        assert len(maps_to) == 3

    def test_prisma_relations(self) -> None:
        refs = [e for e in self.dl.edges if e.edge_type == "REFERENCES"]
        assert len(refs) == 1
        assert "order" in refs[0].source_fqn
        assert "user" in refs[0].target_fqn

    def test_column_primary_keys(self) -> None:
        cols = [n for n in self.dl.nodes if n.label == "Column"]
        pk_cols = [c for c in cols if c.properties.get("is_primary_key")]
        assert len(pk_cols) == 3  # one per table
