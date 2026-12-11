"""C# ORM parser — Entity Framework Core model extraction (regex-based).

Detects entities two ways:
  * ``DbSet<Entity>`` properties on a ``DbContext`` (table name = DbSet name);
  * classes with a ``[Table("name")]`` attribute or a ``[Key]`` property.

Columns come from public scalar properties; ``[Key]`` / an ``Id`` property is
the primary key; ``<Name>Id`` scalar properties and navigation properties of a
known entity type become foreign keys.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo, source_path_of

_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([\w.]+)\s*[;{]", re.MULTILINE)
_DBSET_RE = re.compile(r"DbSet<\s*([\w.]+)\s*>\s+(\w+)\s*\{")
_MODIFIERS = r"(?:public|internal|private|protected|abstract|sealed|static|partial)\s+"
_CLASS_RE = re.compile(rf"(?:\[[^\]]*\]\s*)*(?:{_MODIFIERS})*class\s+(\w+)")
_TABLE_ATTR_RE = re.compile(r'\[Table\s*\(\s*"([^"]+)"')
# A public scalar property: `public <type> <Name> { get; ... }`
_PROP_RE = re.compile(
    r"public\s+(?:virtual\s+|required\s+)*([\w.<>\[\]?]+)\s+(\w+)\s*\{\s*get",
)

_CSHARP_TYPE_MAP: dict[str, str] = {
    "int": "integer", "int32": "integer", "uint": "integer",
    "long": "bigint", "int64": "bigint",
    "short": "smallint", "int16": "smallint", "byte": "smallint",
    "string": "varchar", "char": "varchar", "guid": "uuid",
    "bool": "boolean", "boolean": "boolean",
    "datetime": "timestamp", "datetimeoffset": "timestamp",
    "dateonly": "date", "timeonly": "time", "timespan": "interval",
    "decimal": "numeric", "double": "float", "float": "float",
}

_COLLECTION_PREFIXES = ("ICollection", "List", "IList", "IEnumerable",
                        "HashSet", "ISet", "Collection")


def parse_csharp_orm_files(
    files: list[Path],
    project_path: Path,
    project_id: str,
    namespace_fqns: dict[str, str],
) -> list[TableInfo]:
    """Parse C# files for Entity Framework Core entities."""
    cs_files = [f for f in files if f.suffix == ".cs"]
    sources: dict[Path, str] = {}
    for fp in cs_files:
        try:
            sources[fp] = fp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

    entity_tables = _collect_dbset_tables(sources.values())

    tables: list[TableInfo] = []
    for fp, source in sources.items():
        for table in _parse_file_entities(source, project_id, namespace_fqns, entity_tables):
            table.source_path = source_path_of(fp, project_path)
            tables.append(table)
    _link_foreign_keys(tables, entity_tables)
    return tables


def _collect_dbset_tables(sources: Iterable[str]) -> dict[str, str]:
    """Map entity class name -> table name from every DbContext's DbSet props."""
    mapping: dict[str, str] = {}
    for source in sources:
        for m in _DBSET_RE.finditer(source):
            entity = m.group(1).split(".")[-1]
            mapping[entity] = m.group(2)
    return mapping


def _parse_file_entities(
    source: str,
    project_id: str,
    namespace_fqns: dict[str, str],
    entity_tables: dict[str, str],
) -> list[TableInfo]:
    namespace = _extract_namespace(source)
    tables: list[TableInfo] = []
    for class_name, body, header in _iter_classes(source):
        if "DbContext" in header:
            continue  # the context itself is not a table
        table_attr = _TABLE_ATTR_RE.search(header)
        is_entity = (
            class_name in entity_tables
            or table_attr is not None
            or "[Key]" in body
        )
        if not is_entity:
            continue
        table_name = (
            table_attr.group(1) if table_attr
            else entity_tables.get(class_name, class_name)
        )
        columns = _parse_columns(body)
        if not columns:
            continue
        tables.append(TableInfo(
            name=table_name,
            class_name=class_name,
            class_fqn=_resolve_class_fqn(namespace, class_name, project_id),
            columns=columns,
            foreign_keys=[],
            orm="entityframework",
        ))
    return tables


def _parse_columns(body: str) -> list[ColumnInfo]:
    columns: list[ColumnInfo] = []
    lines = body.splitlines()
    pending_attrs: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            pending_attrs.append(stripped)
            continue
        m = _PROP_RE.search(line)
        if not m:
            if stripped and not stripped.startswith("//"):
                pending_attrs = []
            continue
        type_name, name = m.group(1), m.group(2)
        attrs = " ".join(pending_attrs)
        pending_attrs = []
        if _is_navigation(type_name):
            continue  # navigation property, handled as FK separately
        if "[NotMapped]" in attrs:
            continue
        is_pk = "[Key]" in attrs or name == "Id"
        nullable = type_name.endswith("?") and not is_pk
        columns.append(ColumnInfo(
            name=name,
            data_type=_csharp_type_to_sql(type_name),
            is_primary_key=is_pk,
            is_nullable=nullable,
        ))
    return columns


def _link_foreign_keys(tables: list[TableInfo], entity_tables: dict[str, str]) -> None:
    """Add FK references from ``<Name>Id`` columns to known entity tables."""
    by_class = {t.class_name: t for t in tables}
    for table in tables:
        for col in table.columns:
            if not col.name.endswith("Id") or col.name == "Id":
                continue
            ref_class = col.name[:-2]
            ref = by_class.get(ref_class)
            if ref is None:
                continue
            table.foreign_keys.append((col.name, ref.name, "Id"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iter_classes(source: str) -> Iterator[tuple[str, str, str]]:
    """Yield (class_name, body, header) for each class via brace matching.

    ``header`` spans from the class declaration start (including attributes
    and modifiers) up to the opening brace, so it contains any ``[Table]``
    attribute and the base list (``: DbContext``).
    """
    for m in _CLASS_RE.finditer(source):
        class_name = m.group(1)
        brace = source.find("{", m.end())
        if brace == -1:
            continue
        header = source[m.start():brace]
        body = _match_braces(source, brace)
        yield class_name, body, header


def _match_braces(source: str, open_idx: int) -> str:
    depth = 0
    for i in range(open_idx, len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[open_idx + 1:i]
    return source[open_idx + 1:]


def _is_navigation(type_name: str) -> bool:
    base = type_name.rstrip("?")
    return base[:1].isupper() and (
        base.startswith(_COLLECTION_PREFIXES)
        or base.split("<")[0] not in _SCALAR_BASES
    ) and base.split("<")[0].lower() not in _CSHARP_TYPE_MAP


_SCALAR_BASES = frozenset({
    "int", "Int32", "uint", "long", "Int64", "short", "Int16", "byte",
    "string", "String", "char", "Guid", "bool", "Boolean",
    "DateTime", "DateTimeOffset", "DateOnly", "TimeOnly", "TimeSpan",
    "decimal", "Decimal", "double", "Double", "float", "Single",
})


def _csharp_type_to_sql(type_name: str) -> str:
    base = type_name.rstrip("?").split("<")[0].split(".")[-1]
    if base.endswith("[]"):
        return "bytea" if base[:-2].lower() == "byte" else "jsonb"
    return _CSHARP_TYPE_MAP.get(base.lower(), "varchar")


def _extract_namespace(source: str) -> str:
    m = _NAMESPACE_RE.search(source)
    return m.group(1) if m else ""


def _resolve_class_fqn(namespace: str, class_name: str, project_id: str) -> str:
    if namespace:
        return f"{project_id}::csharp_class/{namespace}.{class_name}"
    return f"{project_id}::csharp_class/{class_name}"
