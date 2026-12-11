"""Rust ORM tables — Diesel's schema (`table!`, `joinable!`) and models (`#[diesel(table_name = …)]`),
SeaORM's entities (`#[derive(DeriveEntityModel)]`, `#[sea_orm(table_name = …)]`, `Relation`).

Each file is read by the same reader L3 uses (`l3_metrics._rust_items`), so a model's class fqn here is
the class node L3 writes and `MAPS_TO` lands on it.

## What it does not do

A Diesel model without `table_name` is not mapped: Diesel's default name (the struct's name in
snake_case, plural) is not guessed. A schema split over macros of its own, a `table!` a build script
writes, and `#[sql_name]` on a table are not read (a column's `#[sql_name]` is). sqlx has no models to
read: its tables come from `.sql` migrations, which the DDL reader reads. Of SeaORM's relations only
`belongs_to` is a foreign key, and only when the entity it names is a module of the project read here;
`has_many` / `has_one` are the other side of one and are not columns.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo, source_path_of
from ai_council_plugins.l3_metrics._rust_items import RsFile, RsType, read_file
from ai_council_plugins.l3_metrics._treesitter_base import node_text, parse_source
from ai_council_plugins.rust_paths import Scope, absolute
from ai_council_plugins.rust_syntax import field_text, leading_attributes

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

_TABLE_NAME = re.compile(r"table_name\s*=\s*\"?([\w:]+)\"?")
_SQL_NAME = re.compile(r"sql_name\s*=\s*\"([^\"]+)\"")
_KEY_VALUE = re.compile(r"(\w+)\s*=\s*\"([^\"]*)\"")
_CAMEL = re.compile(r"(?<!^)(?=[A-Z])")


def parse_rust_orm_files(
    files: list[Path], project_path: Path, project_id: str, l1_metadata: Mapping[str, object],
) -> list[TableInfo]:
    """Every table the project's Rust files declare or map a model to."""
    read = _read(files, project_path, l1_metadata)
    reader = _Reader(project_id, read, frozenset(_mapping(l1_metadata, "package_fqns")))
    return reader.tables()


def _mapping(metadata: Mapping[str, object], key: str) -> dict[str, str]:
    value = metadata.get(key)
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def _read(files: list[Path], project_path: Path, metadata: Mapping[str, object]) -> list[RsFile]:
    modules, roots = _mapping(metadata, "file_modules"), _mapping(metadata, "file_crate_roots")
    read: list[RsFile] = []
    for path in files:
        rel = source_path_of(path, project_path)
        if path.suffix != ".rs" or rel not in modules:
            continue
        try:
            source = path.read_bytes()
        except OSError:
            continue
        root = parse_source(source, "rust").root_node
        read.append(read_file(rel, modules[rel], roots.get(rel, modules[rel]), root))
    return read


class _Reader:
    def __init__(self, project_id: str, files: list[RsFile], modules: frozenset[str]) -> None:
        self._project_id = project_id
        self._files = files
        self._modules = modules
        self._relations = {t.module: t for f in files for t in f.types if t.name == "Relation"}
        self._crate_roots = {module: f.crate_root for f in files for module in f.modules}

    def tables(self) -> list[TableInfo]:
        declared: dict[str, TableInfo] = {}
        joins: list[tuple[str, str, str]] = []
        for rs_file in self._files:
            for invocation in _macro_invocations(rs_file.root):
                self._diesel_macro(invocation, rs_file.rel, declared, joins)
        for child, parent, column in joins:
            if child in declared:
                declared[child].foreign_keys.append((column, parent, _primary_key(declared.get(parent))))
        self._diesel_models(declared)
        return [*declared.values(), *self._sea_orm_entities()]

    def _diesel_macro(
        self, invocation: Node, rel: str, declared: dict[str, TableInfo], joins: list[tuple[str, str, str]],
    ) -> None:
        name = field_text(invocation, "macro").rsplit("::", 1)[-1]
        tree = next((c for c in invocation.children if c.type == "token_tree"), None)
        if tree is None:
            return
        if name == "table":
            for table in _diesel_tables(tree, rel):
                declared.setdefault(table.name, table)
        elif name == "joinable":
            joins.extend(_diesel_join(tree))

    def _diesel_models(self, declared: dict[str, TableInfo]) -> None:
        for rs_file in sorted(self._files, key=lambda f: f.rel):
            for rs_type in rs_file.types:
                table_name = _diesel_table_name(rs_type)
                if rs_type.kind != "struct" or table_name is None:
                    continue
                table = declared.setdefault(table_name, TableInfo(
                    name=table_name, class_name="", class_fqn="", columns=_struct_columns(rs_type, "diesel"),
                    orm="diesel", source_path=rs_file.rel,
                ))
                if not table.class_fqn:
                    table.class_name, table.class_fqn = rs_type.name, self._class_fqn(rs_type)

    def _sea_orm_entities(self) -> list[TableInfo]:
        entities = {t.module: (t, name) for f in self._files for t in f.types if (name := _sea_orm_table(t))}
        tables: list[TableInfo] = []
        for module, (rs_type, name) in sorted(entities.items()):
            table = TableInfo(
                name=name, class_name=rs_type.name, class_fqn=self._class_fqn(rs_type),
                columns=_struct_columns(rs_type, "sea-orm"), orm="sea-orm", source_path=rs_type.file,
            )
            table.foreign_keys = self._sea_orm_keys(module, entities)
            tables.append(table)
        return tables

    def _sea_orm_keys(self, module: str, entities: dict[str, tuple[RsType, str]]) -> list[tuple[str, str, str]]:
        relation = self._relations.get(module)
        body = relation.node.child_by_field_name("body") if relation is not None else None
        keys: list[tuple[str, str, str]] = []
        for variant in body.named_children if body is not None else ():
            values = _sea_orm_arguments(variant)
            target = self._entity_module(values.get("belongs_to", ""), module, relation)
            if target in entities and "from" in values and "to" in values:
                keys.append((_column_of(values["from"]), entities[target][1], _column_of(values["to"])))
        return keys

    def _entity_module(self, written: str, module: str, relation: RsType | None) -> str | None:
        segments = tuple(written.split("::"))[:-1]
        root = self._crate_roots.get(module, module.split(".", 1)[0])
        scope = Scope(module=module, crate_root=root, modules=self._modules, crate_names=frozenset())
        path = absolute(segments, scope) if segments and relation is not None else None
        return ".".join(path) if path else None

    def _class_fqn(self, rs_type: RsType) -> str:
        return f"{self._project_id}::rust_class/{rs_type.dotted}"


def _macro_invocations(container: Node) -> list[Node]:
    """Macros invoked at module level, in inline modules too (`pub mod schema { table! { … } }`)."""
    found: list[Node] = []
    for child in container.children:
        node = child.named_children[0] if child.type == "expression_statement" and child.named_children else child
        body = node.child_by_field_name("body") if node.type == "mod_item" else None
        if node.type == "macro_invocation":
            found.append(node)
        elif body is not None:
            found.extend(_macro_invocations(body))
    return found


def _diesel_tables(tree: Node, rel: str) -> list[TableInfo]:
    """`name (key, …) { column -> Type, … }`, once or more, after any `#[…]` and a `schema.` prefix."""
    tables: list[TableInfo] = []
    pending: str | None = None
    keys: list[str] = []
    for token in tree.children[1:-1]:
        if token.type == "identifier":
            pending = node_text(token)
        elif token.type == "token_tree" and node_text(token).startswith("(") and pending:
            keys = [node_text(t) for t in token.children if t.type == "identifier"]
        elif token.type == "token_tree" and node_text(token).startswith("{") and pending:
            tables.append(TableInfo(
                name=pending, class_name="", class_fqn="", columns=_diesel_columns(token, keys or ["id"]),
                orm="diesel", source_path=rel,
            ))
            pending, keys = None, []
    return tables


def _diesel_columns(tree: Node, keys: list[str]) -> list[ColumnInfo]:
    columns: list[ColumnInfo] = []
    for segment in _split(tree.children[1:-1], ","):
        sql_name = next(
            (m.group(1) for t in segment if t.type == "token_tree" and (m := _SQL_NAME.search(node_text(t)))), None,
        )
        names = [t for t in segment if t.type == "identifier"]
        arrow = next((i for i, t in enumerate(segment) if t.type == "->"), None)
        if arrow is None or not names:
            continue
        written = "".join(node_text(t) for t in segment[arrow + 1:])
        nullable = written.startswith("Nullable<") and written.endswith(">")
        name = sql_name or node_text(segment[arrow - 1])
        columns.append(ColumnInfo(
            name=name, data_type=written[len("Nullable<"):-1] if nullable else written,
            is_primary_key=name in keys, is_nullable=nullable,
        ))
    return columns


def _split(tokens: list[Node], separator: str) -> list[list[Node]]:
    parts: list[list[Node]] = [[]]
    for token in tokens:
        if token.type == separator:
            parts.append([])
        else:
            parts[-1].append(token)
    return [p for p in parts if p]


def _diesel_join(tree: Node) -> list[tuple[str, str, str]]:
    """`joinable!(child -> parent (column))`: the child table's column refers to the parent table."""
    names = [node_text(t) for t in tree.children if t.type == "identifier"]
    column = next((t for t in tree.children if t.type == "token_tree"), None)
    keys = [node_text(t) for t in column.children if t.type == "identifier"] if column is not None else []
    return [(names[0], names[1], keys[0])] if len(names) >= 2 and keys else []


def _primary_key(table: TableInfo | None) -> str:
    keys = [c.name for c in table.columns if c.is_primary_key] if table is not None else []
    return keys[0] if keys else "id"


def _diesel_table_name(rs_type: RsType) -> str | None:
    """`#[diesel(table_name = …)]`, or Diesel 1's `#[table_name = "…"]` — by the attribute's own path,
    since `#[sea_orm(table_name = …)]` names a table in the same words."""
    for attribute in leading_attributes(rs_type.node):
        match = _TABLE_NAME.search(node_text(attribute))
        if match and _attribute_path(attribute) in ("diesel", "table_name"):
            return match.group(1).rsplit("::", 1)[-1]
    return None


def _sea_orm_table(rs_type: RsType) -> str | None:
    if rs_type.kind != "struct":
        return None
    derives = " ".join(node_text(a) for a in leading_attributes(rs_type.node) if "derive" in node_text(a))
    if "DeriveEntityModel" not in derives:
        return None
    for attribute in leading_attributes(rs_type.node):
        values = dict(_KEY_VALUE.findall(node_text(attribute)))
        if _attribute_path(attribute) == "sea_orm" and "table_name" in values:
            return values["table_name"]
    return None


def _attribute_path(attribute: Node) -> str:
    inner = next((c for c in attribute.children if c.type == "attribute"), None)
    return node_text(inner.children[0]) if inner is not None and inner.children else ""


def _sea_orm_arguments(variant: Node) -> dict[str, str]:
    values: dict[str, str] = {}
    for attribute in leading_attributes(variant):
        if _attribute_path(attribute) == "sea_orm":
            values.update(_KEY_VALUE.findall(node_text(attribute)))
    return values


def _column_of(written: str) -> str:
    """`Column::FruitId` → `fruit_id`: SeaORM's column enum names a column in UpperCamelCase."""
    return _CAMEL.sub("_", written.rsplit("::", 1)[-1]).lower()


def _struct_columns(rs_type: RsType, orm: str) -> list[ColumnInfo]:
    columns: list[ColumnInfo] = []
    for name, written in rs_type.fields().items():
        text = node_text(written)
        nullable = text.startswith("Option<") and text.endswith(">")
        field = written.parent
        is_key = orm == "sea-orm" and field is not None and any(
            "primary_key" in node_text(a) for a in leading_attributes(field)
        )
        columns.append(ColumnInfo(
            name=name, data_type=text[len("Option<"):-1] if nullable else text,
            is_primary_key=is_key, is_nullable=nullable,
        ))
    return columns
