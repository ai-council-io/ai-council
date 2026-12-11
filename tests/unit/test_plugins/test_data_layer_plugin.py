"""Unit tests for Data Layer plugin integration."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.data_layer.plugin import DataLayerPlugin


@pytest.fixture()
def plugin() -> DataLayerPlugin:
    return DataLayerPlugin()


def _write_file(project: Path, relpath: str, content: str) -> Path:
    p = project / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


class TestDataLayerPlugin:
    def test_python_sqlalchemy(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        f = _write_file(tmp_path, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import String, Integer

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                name: Mapped[str] = mapped_column(String(255))
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.PYTHON,
            files=[f],
            previous_results={
                "L1_structure": AnalysisResult(
                    layer="L1_structure",
                    language=Language.PYTHON,
                    metadata={"module_fqns": {}},
                ),
            },
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        assert result is not None
        assert result.layer == "data_layer"
        assert result.metadata["table_count"] == 1

        table_nodes = [n for n in result.nodes if n.label == "Table"]
        assert len(table_nodes) == 1
        assert table_nodes[0].properties["name"] == "users"

        ds_nodes = [n for n in result.nodes if n.label == "DataSource"]
        assert len(ds_nodes) == 1

        col_nodes = [n for n in result.nodes if n.label == "Column"]
        assert len(col_nodes) == 2

        maps_to = [e for e in result.edges if e.edge_type == "MAPS_TO"]
        assert len(maps_to) == 1
        assert maps_to[0].properties["orm"] == "sqlalchemy"

    def test_no_orm_returns_empty(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        f = _write_file(tmp_path, "app.py", """\
            def hello():
                return "world"
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.PYTHON,
            files=[f],
            previous_results={},
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        assert result is not None
        assert result.metadata["table_count"] == 0
        assert len(result.nodes) == 0

    def test_prisma_ts(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        _write_file(tmp_path, "prisma/schema.prisma", """\
            model User {
              id   Int    @id @default(autoincrement())
              name String
            }
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.TYPESCRIPT,
            files=[],
            previous_results={},
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        assert result is not None
        assert result.metadata["table_count"] == 1

    def test_ddl_files(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        _write_file(tmp_path, "schema.sql", """\
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name VARCHAR(255)
            );
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.PYTHON,
            files=[],
            previous_results={},
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        assert result is not None
        assert result.metadata["table_count"] == 1
        assert "ddl" in result.metadata["orm_types"]

    def test_references_edges(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        f = _write_file(tmp_path, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer, ForeignKey

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)

            class Order(Base):
                __tablename__ = "orders"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.PYTHON,
            files=[f],
            previous_results={},
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        refs = [e for e in result.edges if e.edge_type == "REFERENCES"]
        assert len(refs) == 1
        assert "orders" in refs[0].source_fqn
        assert "users" in refs[0].target_fqn

    def test_has_column_edges(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        f = _write_file(tmp_path, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer, String

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                name: Mapped[str] = mapped_column(String(255))
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.PYTHON,
            files=[f],
            previous_results={},
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        has_col = [e for e in result.edges if e.edge_type == "HAS_COLUMN"]
        assert len(has_col) == 2

    def test_contains_edges(self, plugin: DataLayerPlugin, tmp_path: Path) -> None:
        f = _write_file(tmp_path, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
        """)
        context = AnalysisContext(
            project_id="test",
            project_path=tmp_path,
            language=Language.PYTHON,
            files=[f],
            previous_results={},
        )
        result = plugin.analyze_data_layer(context=context)
        assert result is not None
        contains = [e for e in result.edges if e.edge_type == "CONTAINS" and "datasource" in e.source_fqn]
        assert len(contains) == 1
