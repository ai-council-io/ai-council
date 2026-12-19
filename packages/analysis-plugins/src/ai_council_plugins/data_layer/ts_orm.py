"""TypeScript ORM parser — Prisma schema and TypeORM decorator extraction.

What the TypeORM half does NOT do: evaluate code. Decorators are read from source text with
comments and string literals masked (`source_text`) — a table name built at run time, a
decorator re-exported under another name, or a regex literal holding a quote is not understood.
A decorator's argument is read by balanced brackets and its options by key (ADR-204): reading it
to the first ``)`` lost an entity behind ``@Unique([…])`` and a column whose options held an
arrow function, and the first quoted word was taken as the name whatever key it belonged to.
"""

from __future__ import annotations

import re
from pathlib import Path

from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo, source_path_of
from ai_council_plugins.data_layer.source_text import (
    Annotation,
    annotations_in,
    closing,
    declaration_start,
    masked,
    read_annotations,
    string_literal,
    top_level_split,
)
from ai_council_plugins.node_identity import entity_suffix


def parse_ts_orm_files(
    files: list[Path],
    project_path: Path,
    project_id: str,
    module_fqns: dict[str, str],
) -> list[TableInfo]:
    """Parse TypeScript files for ORM model definitions.

    Detects Prisma schema files and TypeORM decorator patterns.
    """
    tables: list[TableInfo] = []
    _collect_prisma_models(project_path, project_id, tables)
    _collect_typeorm_entities(files, project_path, project_id, module_fqns, tables)
    return tables


def _collect_prisma_models(
    project_path: Path, project_id: str, tables: list[TableInfo],
) -> None:
    """Find and parse all schema.prisma files under the project."""
    for prisma_file in project_path.rglob("schema.prisma"):
        for table in _parse_prisma_schema(prisma_file, project_id):
            table.source_path = source_path_of(prisma_file, project_path)
            table.class_fqn += entity_suffix(table.source_path)
            tables.append(table)


def _collect_typeorm_entities(
    files: list[Path],
    project_path: Path,
    project_id: str,
    module_fqns: dict[str, str],
    tables: list[TableInfo],
) -> None:
    """Scan TypeScript files for @Entity() decorators and parse them."""
    for file_path in files:
        if file_path.suffix not in (".ts", ".js"):
            continue
        source = _read_file_safe(file_path)
        if source is None or ("@Entity" not in source and "@entity" not in source):
            continue
        for table in _parse_typeorm_entities(source, file_path, project_id, module_fqns):
            table.source_path = source_path_of(file_path, project_path)
            tables.append(table)


def _read_file_safe(file_path: Path) -> str | None:
    """Read a file, returning None on OS or encoding errors."""
    try:
        return file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


_PRISMA_MODEL_RE = re.compile(r"model\s+(\w+)\s*\{(.*?)\}", re.DOTALL)


def _parse_prisma_schema(schema_path: Path, project_id: str) -> list[TableInfo]:
    """Parse a Prisma schema file for model definitions."""
    source = _read_file_safe(schema_path)
    if source is None:
        return []

    tables: list[TableInfo] = []
    for match in _PRISMA_MODEL_RE.finditer(source):
        table = _parse_prisma_model(match.group(1), match.group(2), project_id)
        if table:
            tables.append(table)
    return tables


def _parse_prisma_model(
    model_name: str, body: str, project_id: str,
) -> TableInfo | None:
    """Parse a single Prisma model block into a TableInfo."""
    columns: list[ColumnInfo] = []
    foreign_keys: list[tuple[str, str, str]] = []

    for line in body.strip().split("\n"):
        line = line.strip()
        if not line or line.startswith("//") or line.startswith("@@"):
            continue
        col_info, fk_info = _parse_prisma_field(line)
        if col_info:
            columns.append(col_info)
        if fk_info:
            foreign_keys.append(fk_info)

    if not columns:
        return None

    return TableInfo(
        name=_prisma_model_to_table(model_name),
        class_name=model_name,
        class_fqn=f"{project_id}::prisma_model/{model_name}",
        columns=columns,
        foreign_keys=foreign_keys,
        orm="prisma",
    )


_PRISMA_FIELD_RE = re.compile(r"(\w+)\s+(\w+)(\??)(\[\])?\s*(.*)")


def _parse_prisma_field(line: str) -> tuple[ColumnInfo | None, tuple[str, str, str] | None]:
    """Parse a single Prisma field line."""
    field_match = _PRISMA_FIELD_RE.match(line)
    if not field_match:
        return None, None

    name = field_match.group(1)
    type_name = field_match.group(2)
    optional = field_match.group(3) == "?"
    is_array = field_match.group(4) == "[]"
    attrs = field_match.group(5)
    is_builtin = type_name in _PRISMA_TYPE_MAP

    if type_name[0].isupper() and not is_builtin:
        return _parse_prisma_relation(type_name, is_array, attrs)

    return _parse_prisma_column(name, type_name, optional, attrs), None


def _parse_prisma_relation(
    type_name: str, is_array: bool, attrs: str,
) -> tuple[None, tuple[str, str, str] | None]:
    """Handle a Prisma relation field (model reference or array skip)."""
    if is_array:
        return None, None
    ref_table = _prisma_model_to_table(type_name)
    fk_col = f"{_to_camel_lower(type_name)}Id"
    fk_match = re.search(r"@relation\s*\(.*?fields:\s*\[(\w+)\]", attrs)
    if fk_match:
        fk_col = fk_match.group(1)
    return None, (fk_col, ref_table, "id")


def _parse_prisma_column(
    name: str, type_name: str, optional: bool, attrs: str,
) -> ColumnInfo:
    """Build a ColumnInfo from a Prisma scalar field."""
    is_pk = "@id" in attrs
    return ColumnInfo(
        name=name,
        data_type=_prisma_type_to_sql(type_name),
        is_primary_key=is_pk,
        is_nullable=optional and not is_pk,
        is_indexed="@unique" in attrs,
        has_default="@default" in attrs,
    )


_PRISMA_TYPE_MAP: dict[str, str] = {
    "Int": "integer",
    "BigInt": "bigint",
    "Float": "float",
    "Decimal": "numeric",
    "String": "varchar",
    "Boolean": "boolean",
    "DateTime": "timestamp",
    "Json": "jsonb",
    "Bytes": "bytea",
}


def _prisma_type_to_sql(type_name: str) -> str:
    return _PRISMA_TYPE_MAP.get(type_name, type_name.lower())


def _prisma_model_to_table(model_name: str) -> str:
    """Convert PascalCase Prisma model name to snake_case table name."""
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", model_name)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", s1).lower()


def _to_camel_lower(name: str) -> str:
    """Convert PascalCase to camelCase."""
    if not name:
        return name
    return name[0].lower() + name[1:]


#: Words that may stand between an entity's decorators and its ``class`` keyword.
_TS_MODIFIERS = frozenset({"export", "default", "abstract", "declare"})
_CLASS_KEYWORD_RE = re.compile(r"\bclass\s+(\w+)")
#: The decorators that make a property a column; the primary ones mark the key.
_COLUMN_DECORATORS = frozenset({"Column", "PrimaryColumn", "PrimaryGeneratedColumn"})
_PRIMARY_DECORATORS = frozenset({"PrimaryColumn", "PrimaryGeneratedColumn"})
# A class property after its decorators: ``[modifiers] name[!?][: Type]``.
_TS_PROPERTY_RE = re.compile(
    r"\s*(?:(?:public|private|protected|readonly|declare)\s+)*(\w+)\s*[!?]?\s*(?::\s*([\w.]+))?",
)
_TYPEORM_FK_RE = re.compile(r"@ManyToOne\s*\(\s*\(\s*\)\s*=>\s*(\w+)")


def _parse_typeorm_entities(
    source: str,
    file_path: Path,
    project_id: str,
    module_fqns: dict[str, str],
) -> list[TableInfo]:
    """Parse TypeORM @Entity() decorated classes."""
    mask = masked(source, backticks=True)
    tables: list[TableInfo] = []
    for match in _CLASS_KEYWORD_RE.finditer(mask):
        start = declaration_start(mask, match.start(), _TS_MODIFIERS)
        decorators = annotations_in(source[start:match.start()], backticks=True)
        entity = next((d for d in decorators if d.name == "Entity"), None)
        if entity is None:
            continue
        brace = mask.find("{", match.end())
        if brace == -1:
            continue
        end = closing(mask, brace)
        table = _parse_single_typeorm_entity(
            match.group(1), entity, source[brace + 1:end - 1], project_id,
        )
        if table:
            tables.append(table)
    return tables


def _parse_single_typeorm_entity(
    class_name: str, entity: Annotation, class_body: str, project_id: str,
) -> TableInfo | None:
    """Parse one @Entity()-decorated class into a TableInfo."""
    positional, options = _decorator_arguments(entity.args)
    table_name = positional or string_literal(options.get("name", "")) or _prisma_model_to_table(
        class_name,
    )
    columns = _extract_typeorm_columns(class_body)
    if not columns:
        return None

    return TableInfo(
        name=table_name,
        class_name=class_name,
        class_fqn=f"{project_id}::ts_class/{class_name}",
        columns=columns,
        foreign_keys=_extract_typeorm_foreign_keys(class_body),
        orm="typeorm",
    )


def _decorator_arguments(args: str) -> tuple[str | None, dict[str, str]]:
    """A decorator's leading string argument, and the keys of its object-literal arguments.

    ``("orders", { schema: "x" })`` → ``("orders", {"schema": '"x"'})``; values stay as source
    text, so a caller reads a string with `string_literal` and a flag by comparison.
    """
    parts = [p.strip() for p in top_level_split(args, backticks=True) if p.strip()]
    positional = string_literal(parts[0]) if parts else None
    options: dict[str, str] = {}
    for part in parts:
        if not (part.startswith("{") and part.endswith("}")):
            continue
        for entry in top_level_split(part[1:-1], backticks=True):
            colon = masked(entry, backticks=True).find(":")
            if colon < 0:
                continue
            options[entry[:colon].strip().strip("'\"")] = entry[colon + 1:].strip()
    return positional, options


def _extract_typeorm_columns(class_body: str) -> list[ColumnInfo]:
    """Extract column definitions from a TypeORM class body.

    The body is walked once: a method body or an object literal is one ``{ … }`` jumped over
    whole, and each run of decorators is read with its arguments balanced, then the property
    it stands on.
    """
    mask = masked(class_body, backticks=True)
    columns: list[ColumnInfo] = []
    i = 0
    while i < len(mask):
        ch = mask[i]
        if ch in "({[":
            i = closing(mask, i)
            continue
        if ch != "@":
            i += 1
            continue
        decorators, after = read_annotations(class_body, mask, i)
        prop = _TS_PROPERTY_RE.match(mask, after)
        column = next((d for d in decorators if d.name in _COLUMN_DECORATORS), None)
        if prop and column is not None:
            columns.append(_typeorm_column(column, prop.group(1), prop.group(2) or ""))
        i = prop.end() if prop and prop.end() > after else max(after, i + 1)
    return columns


def _typeorm_column(column: Annotation, prop: str, ts_type: str) -> ColumnInfo:
    """One TypeORM column: its name and type BY KEY, never the first quoted word."""
    positional, options = _decorator_arguments(column.args)
    is_pk = column.name in _PRIMARY_DECORATORS
    data_type = (
        string_literal(options.get("type", "")) or positional or _ts_type_to_sql(ts_type)
    )
    return ColumnInfo(
        name=string_literal(options.get("name", "")) or prop,
        data_type=data_type,
        is_primary_key=is_pk,
        is_nullable=options.get("nullable", "").strip() == "true" and not is_pk,
        has_default=is_pk,
    )


def _extract_typeorm_foreign_keys(class_body: str) -> list[tuple[str, str, str]]:
    """Extract foreign key info from @ManyToOne decorators."""
    foreign_keys: list[tuple[str, str, str]] = []
    for fk_match in _TYPEORM_FK_RE.finditer(class_body):
        ref_class = fk_match.group(1)
        ref_table = _prisma_model_to_table(ref_class)
        fk_col = f"{_to_camel_lower(ref_class)}Id"
        foreign_keys.append((fk_col, ref_table, "id"))
    return foreign_keys


_TS_TYPE_MAP: dict[str, str] = {
    "number": "integer",
    "string": "varchar",
    "boolean": "boolean",
    "Date": "timestamp",
}


def _ts_type_to_sql(type_name: str) -> str:
    return _TS_TYPE_MAP.get(type_name, "unknown")
