"""Data Layer plugin — ORM model, DDL, and migration parsing (FR-21).

Creates:
  - DataSource nodes (one per project, source type)
  - Table nodes with FQN `{project_id}::table/{table_name}`
  - Column nodes with FQN `{project_id}::column/{table_name}.{column_name}`
  - CONTAINS edges (DataSource → Table)
  - HAS_COLUMN edges (Table → Column)
  - REFERENCES edges (Table → Table, via foreign keys)
  - MAPS_TO edges (Class → Table, for ORM-mapped classes)
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ai_council_shared.testness import is_test_path

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.data_layer.csharp_orm import parse_csharp_orm_files
from ai_council_plugins.data_layer.ddl_parser import parse_ddl_files
from ai_council_plugins.data_layer.jvm_orm import parse_jvm_orm_files
from ai_council_plugins.data_layer.php_orm import parse_php_orm_files
from ai_council_plugins.data_layer.python_orm import TableInfo, parse_python_orm_files
from ai_council_plugins.data_layer.rust_orm import parse_rust_orm_files
from ai_council_plugins.data_layer.ts_orm import parse_ts_orm_files
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ai_council_plugins.context import AnalysisContext


def _to_snake_case(name: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", s1).lower()


class DataLayerPlugin:
    """Data Layer analysis — ORM model and DDL parsing.

    Supports:
      - Python: SQLAlchemy, Django ORM
      - PHP: Eloquent, Doctrine
      - TypeScript: Prisma, TypeORM
      - C#: Entity Framework Core
      - Java / Kotlin: JPA / Hibernate
      - Rust: Diesel, SeaORM
      - SQL DDL files (language-agnostic)
    """

    @hookimpl
    def analyze_data_layer(self, context: AnalysisContext) -> AnalysisResult | None:
        l1_result = context.previous_results.get("L1_structure")
        all_tables = _collect_tables(context, l1_result.metadata if l1_result else {})

        if not all_tables:
            return AnalysisResult(
                layer="data_layer",
                language=context.language,
                metadata={"table_count": 0},
            )

        table_map, test_only = _deduplicate_tables(all_tables)

        nodes, edges, table_fqn_map = _build_table_nodes(
            context.project_id, table_map, test_only,
        )
        edges.extend(_build_fk_edges(table_map, table_fqn_map))
        _add_prisma_models(all_tables, table_fqn_map, nodes, edges)

        orm_types = {t.orm for t in table_map.values()}

        return AnalysisResult(
            layer="data_layer",
            language=context.language,
            nodes=nodes,
            edges=edges,
            metadata={
                "table_count": len(table_map),
                "table_names": sorted(table_map.keys()),
                "orm_types": sorted(orm_types),
                "table_fqn_map": table_fqn_map,
            },
        )


def _collect_tables(context: AnalysisContext, l1_metadata: Mapping[str, object]) -> list[TableInfo]:
    """Collect tables from the language's ORM reader, if it has one, and from DDL files."""
    reader = _ORM_READERS.get(context.language)
    tables = reader(context, l1_metadata) if reader is not None else []
    tables.extend(parse_ddl_files(context.project_path, context.project_id))
    return tables


def _l1_map(l1_metadata: Mapping[str, object], key: str) -> dict[str, str]:
    value = l1_metadata.get(key)
    return dict(value) if isinstance(value, dict) else {}


def _python_tables(context: AnalysisContext, l1: Mapping[str, object]) -> list[TableInfo]:
    return parse_python_orm_files(context.files, context.project_path, context.project_id, _l1_map(l1, "module_fqns"))


def _php_tables(context: AnalysisContext, _l1: Mapping[str, object]) -> list[TableInfo]:
    return parse_php_orm_files(context.files, context.project_path, context.project_id)


def _ts_tables(context: AnalysisContext, l1: Mapping[str, object]) -> list[TableInfo]:
    return parse_ts_orm_files(context.files, context.project_path, context.project_id, _l1_map(l1, "module_fqns"))


def _csharp_tables(context: AnalysisContext, l1: Mapping[str, object]) -> list[TableInfo]:
    namespaces = _l1_map(l1, "namespace_fqns")
    return parse_csharp_orm_files(context.files, context.project_path, context.project_id, namespaces)


def _jvm_tables(context: AnalysisContext, _l1: Mapping[str, object]) -> list[TableInfo]:
    return parse_jvm_orm_files(context.files, context.project_path, context.project_id, context.language.value)


def _rust_tables(context: AnalysisContext, l1: Mapping[str, object]) -> list[TableInfo]:
    return parse_rust_orm_files(context.files, context.project_path, context.project_id, l1)


#: Each language's ORM reader. A language without one still has its DDL files read.
_ORM_READERS: dict[Language, Callable[[AnalysisContext, Mapping[str, object]], list[TableInfo]]] = {
    Language.PYTHON: _python_tables,
    Language.PHP: _php_tables,
    Language.TYPESCRIPT: _ts_tables,
    Language.JAVASCRIPT: _ts_tables,
    Language.CSHARP: _csharp_tables,
    Language.JAVA: _jvm_tables,
    Language.KOTLIN: _jvm_tables,
    Language.RUST: _rust_tables,
}


def _build_table_nodes(
    project_id: str,
    table_map: dict[str, TableInfo],
    test_only: set[str],
) -> tuple[list[NodeData], list[EdgeData], dict[str, str]]:
    """Create DataSource, Table, and Column nodes with edges."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    table_fqn_map: dict[str, str] = {}

    orm_types = {t.orm for t in table_map.values()}
    ds_node = _create_datasource_node(project_id, orm_types)
    ds_fqn = ds_node.fqn
    nodes.append(ds_node)

    for table in table_map.values():
        table_fqn = f"{project_id}::table/{table.name}"
        table_fqn_map[table.name] = table_fqn

        t_nodes, t_edges = _build_single_table(
            project_id, table, table_fqn, ds_fqn, is_test=table.name in test_only,
        )
        nodes.extend(t_nodes)
        edges.extend(t_edges)

    return nodes, edges, table_fqn_map


def _build_single_table(
    project_id: str,
    table: TableInfo,
    table_fqn: str,
    ds_fqn: str,
    *,
    is_test: bool,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build nodes and edges for a single table with its columns.

    ``is_test`` is written as ``True`` or ``None`` — never left out: `None` tells the writer to
    REMOVE a mark an earlier analysis stored, when the table stopped being test-only.
    """
    mark: bool | None = True if is_test else None
    nodes: list[NodeData] = [
        NodeData(
            fqn=table_fqn,
            label="Table",
            properties={
                "name": table.name,
                "qualified_name": f"main_db.public.{table.name}",
                "schema_name": "public",
                "orm": table.orm,
                "class_name": table.class_name,
                "source_path": table.source_path,
                "is_test": mark,
            },
        ),
    ]
    edges: list[EdgeData] = [
        EdgeData(source_fqn=ds_fqn, target_fqn=table_fqn, edge_type="CONTAINS"),
    ]

    col_nodes, col_edges = _build_column_nodes(project_id, table, table_fqn, mark)
    nodes.extend(col_nodes)
    edges.extend(col_edges)

    maps_to = _build_maps_to_edge(table, table_fqn)
    if maps_to:
        edges.append(maps_to)

    return nodes, edges


def _deduplicate_tables(all_tables: list[TableInfo]) -> tuple[dict[str, TableInfo], set[str]]:
    """One table per name, and the names only test code declares (ADR-204).

    The declaration that represents a name: an ORM model before a DDL statement, production
    code before test code, then the first read. A name is test-only when EVERY file declaring it
    is test code by `is_test_path` — the rule `node_row` marks every node with a path by — so a
    table production code maps is production whatever fixtures also declare it.
    """
    groups: dict[str, list[TableInfo]] = {}
    for table in all_tables:
        groups.setdefault(table.name, []).append(table)
    table_map = {
        name: min(group, key=lambda t: (t.orm == "ddl", is_test_path(t.source_path)))
        for name, group in groups.items()
    }
    test_only = {
        name for name, group in groups.items()
        if all(t.source_path and is_test_path(t.source_path) for t in group)
    }
    return table_map, test_only


def _create_datasource_node(project_id: str, orm_types: set[str]) -> NodeData:
    """Create a DataSource node for the project."""
    ds_source = "orm_models" if orm_types - {"ddl"} else "ddl_file"
    return NodeData(
        fqn=f"{project_id}::datasource/main_db",
        label="DataSource",
        properties={
            "name": "main_db",
            "type": "detected",
            "imported_from": ds_source,
        },
    )


def _build_column_nodes(
    project_id: str,
    table: TableInfo,
    table_fqn: str,
    mark: bool | None,
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build Column nodes and HAS_COLUMN edges for a table."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for col in table.columns:
        col_fqn = f"{project_id}::column/{table.name}.{col.name}"
        nodes.append(NodeData(
            fqn=col_fqn,
            label="Column",
            properties={
                "name": col.name,
                "data_type": col.data_type,
                "is_primary_key": col.is_primary_key,
                "is_nullable": col.is_nullable,
                "is_indexed": col.is_indexed,
                "has_default": col.has_default,
                "is_test": mark,
            },
        ))
        edges.append(EdgeData(
            source_fqn=table_fqn, target_fqn=col_fqn, edge_type="HAS_COLUMN",
        ))
    return nodes, edges


def _build_maps_to_edge(table: TableInfo, table_fqn: str) -> EdgeData | None:
    """Build a MAPS_TO edge from the ORM class to the table, if applicable."""
    if table.class_fqn and table.orm not in {"ddl", "prisma"}:
        return EdgeData(
            source_fqn=table.class_fqn,
            target_fqn=table_fqn,
            edge_type="MAPS_TO",
            properties={"orm": table.orm, "confidence": 1.0},
        )
    return None


def _add_prisma_models(
    tables: list[TableInfo], table_fqns: dict[str, str], nodes: list[NodeData], edges: list[EdgeData],
) -> None:
    """Keep declarations in separate schemas even when they map to the same table node."""
    for model in tables:
        if model.orm != "prisma":
            continue
        nodes.append(NodeData(
            fqn=model.class_fqn, label="PrismaModel",
            properties={"name": model.class_name, "file_path": model.source_path, "orm": model.orm},
        ))
        edges.append(EdgeData(
            source_fqn=model.class_fqn, target_fqn=table_fqns[model.name], edge_type="MAPS_TO",
            properties={"orm": model.orm, "confidence": 1.0},
        ))


def _build_fk_edges(
    table_map: dict[str, TableInfo],
    table_fqn_map: dict[str, str],
) -> list[EdgeData]:
    """Build REFERENCES edges from foreign key definitions."""
    edges: list[EdgeData] = []

    class_to_table: dict[str, str] = {}
    for table in table_map.values():
        if table.class_name:
            class_to_table[table.class_name.lower()] = table.name
            class_to_table[_to_snake_case(table.class_name)] = table.name

    for table in table_map.values():
        table_fqn = table_fqn_map[table.name]
        for fk_col, ref_table, ref_col in table.foreign_keys:
            ref_fqn = table_fqn_map.get(ref_table)
            if not ref_fqn:
                resolved = class_to_table.get(ref_table.lower())
                if resolved:
                    ref_fqn = table_fqn_map.get(resolved)
            if ref_fqn:
                edges.append(EdgeData(
                    source_fqn=table_fqn,
                    target_fqn=ref_fqn,
                    edge_type="REFERENCES",
                    properties={
                        "column": fk_col,
                        "referenced_column": ref_col,
                    },
                ))

    return edges
