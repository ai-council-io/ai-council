"""SQL DDL parser — extracts tables, columns, and foreign keys from SQL files."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo, source_path_of

_SQL_TYPE_MAP: dict[str, str] = {
    "int": "integer",
    "bigint": "bigint",
    "smallint": "smallint",
    "tinyint": "smallint",
    "serial": "integer",
    "bigserial": "bigint",
    "varchar": "varchar",
    "character varying": "varchar",
    "char": "char",
    "text": "text",
    "boolean": "boolean",
    "bool": "boolean",
    "float": "float",
    "double": "float",
    "real": "float",
    "decimal": "numeric",
    "numeric": "numeric",
    "timestamp": "timestamp",
    "timestamptz": "timestamp",
    "date": "date",
    "time": "time",
    "json": "json",
    "jsonb": "jsonb",
    "uuid": "uuid",
    "bytea": "bytea",
    "blob": "bytea",
}


def parse_ddl_files(
    project_path: Path,
    project_id: str,
) -> list[TableInfo]:
    """Parse SQL files in the project for CREATE TABLE statements."""
    tables: list[TableInfo] = []

    sql_files = sorted(project_path.rglob("*.sql"))
    for sql_file in sql_files:
        try:
            source = sql_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        for table in parse_ddl_source(source, project_id):
            table.source_path = source_path_of(sql_file, project_path)
            tables.append(table)

    return tables


_CREATE_TABLE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"]?(\w+)[`\"]?\s*\(", re.IGNORECASE,
)


def _create_table_bodies(source: str) -> Iterator[tuple[str, str]]:
    """(table name, the text between the parentheses that open and close its definition), in order.

    The body ends where its parentheses close, not at the next `);`: a MySQL dump ends a table with its
    options (`) ENGINE=InnoDB DEFAULT CHARSET=utf8;`), and reading up to the next `);` made the first
    table of a dump swallow the tables after it — huge-crm's `init.sql` (206 tables), 2026-10-06.
    """
    position = 0
    while (match := _CREATE_TABLE.search(source, position)) is not None:
        end = _closing_parenthesis(source, match.end())
        if end is None:
            return
        yield match.group(1), source[match.end():end]
        position = end + 1


def _closing_parenthesis(source: str, start: int) -> int | None:
    """The index of the `)` closing the `(` just before *start*; quoted text and comments do not count."""
    depth, quote, index = 1, "", start
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\" and quote != "`":
                index += 1
            elif char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif source.startswith("--", index):
            newline = source.find("\n", index)
            index = len(source) if newline < 0 else newline
        elif source.startswith("/*", index):
            close = source.find("*/", index + 2)
            index = len(source) if close < 0 else close + 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def parse_ddl_source(source: str, project_id: str) -> list[TableInfo]:
    """Parse DDL source text for CREATE TABLE statements."""
    tables: list[TableInfo] = []

    for table_name, body in _create_table_bodies(source):
        columns, foreign_keys = _parse_create_table_body(body)

        if columns:
            tables.append(TableInfo(
                name=table_name,
                class_name="",
                class_fqn=f"{project_id}::ddl_table/{table_name}",
                columns=columns,
                foreign_keys=foreign_keys,
                orm="ddl",
            ))

    return tables


def _parse_create_table_body(
    body: str,
) -> tuple[list[ColumnInfo], list[tuple[str, str, str]]]:
    """Parse the body of a CREATE TABLE statement."""
    columns: list[ColumnInfo] = []
    foreign_keys: list[tuple[str, str, str]] = []

    lines = _split_ddl_body(body)

    pk_columns: set[str] = set()

    for line in lines:
        line = line.strip().rstrip(",")
        if not line:
            continue

        upper_line = line.upper().lstrip()

        if upper_line.startswith("PRIMARY KEY"):
            pk_match = re.search(r"\(([^)]+)\)", line)
            if pk_match:
                pk_columns.update(
                    col.strip().strip("`\"") for col in pk_match.group(1).split(",")
                )
            continue

        if upper_line.startswith("FOREIGN KEY") or upper_line.startswith("CONSTRAINT"):
            fk = _parse_foreign_key_constraint(line)
            if fk:
                foreign_keys.append(fk)
            continue

        if upper_line.startswith(("INDEX", "UNIQUE", "KEY", "CHECK")):
            continue

        col_info = _parse_column_definition(line)
        if col_info:
            columns.append(col_info)

    _apply_primary_keys(columns, pk_columns)

    return columns, foreign_keys


def _apply_primary_keys(columns: list[ColumnInfo], pk_columns: set[str]) -> None:
    """Apply PRIMARY KEY constraint to matching columns."""
    for col in columns:
        if col.name in pk_columns:
            col.is_primary_key = True
            col.is_nullable = False


def _split_ddl_body(body: str) -> list[str]:
    """Split CREATE TABLE body into individual lines/definitions."""
    lines: list[str] = []
    depth = 0
    current = ""
    for char in body:
        if char == "(":
            depth += 1
            current += char
        elif char == ")":
            depth -= 1
            current += char
        elif char == "," and depth == 0:
            lines.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        lines.append(current.strip())
    return lines


def _parse_column_definition(line: str) -> ColumnInfo | None:
    """Parse a single column definition line. A quoted name is read whole — `` `Opportunity ID` `` is
    one column, not `Opportunity` (huge-crm's BI views, 2026-10-06)."""
    col_match = re.match(
        r"(?:`([^`]+)`|\"([^\"]+)\"|(\w+))\s+(\w+(?:\([^)]*\))?)\s*(.*)",
        line.strip(),
        re.IGNORECASE,
    )
    if not col_match:
        return None

    name = next(group for group in col_match.group(1, 2, 3) if group is not None)
    data_type = col_match.group(4).lower()
    rest = col_match.group(5).upper()

    is_pk = "PRIMARY KEY" in rest
    is_nullable = "NOT NULL" not in rest and not is_pk
    has_default = "DEFAULT" in rest
    is_indexed = "UNIQUE" in rest

    is_pk, is_nullable, has_default = _detect_auto_increment(
        data_type, rest, is_pk, is_nullable, has_default,
    )

    return ColumnInfo(
        name=name,
        data_type=_normalize_sql_type(data_type),
        is_primary_key=is_pk,
        is_nullable=is_nullable,
        is_indexed=is_indexed,
        has_default=has_default,
    )


def _detect_auto_increment(
    data_type: str,
    rest: str,
    is_pk: bool,
    is_nullable: bool,
    has_default: bool,
) -> tuple[bool, bool, bool]:
    """Detect SERIAL/AUTO_INCREMENT and override PK/nullable/default flags."""
    if "SERIAL" in data_type.upper() or "AUTO_INCREMENT" in rest:
        return True, False, True
    return is_pk, is_nullable, has_default


def _parse_foreign_key_constraint(
    line: str,
) -> tuple[str, str, str] | None:
    """Parse a FOREIGN KEY or CONSTRAINT line."""
    fk_match = re.search(
        r"FOREIGN\s+KEY\s*\([`\"]?(\w+)[`\"]?\)\s*REFERENCES\s+[`\"]?(\w+)[`\"]?\s*\([`\"]?(\w+)[`\"]?\)",
        line,
        re.IGNORECASE,
    )
    if fk_match:
        return (fk_match.group(1), fk_match.group(2), fk_match.group(3))
    return None


def _normalize_sql_type(data_type: str) -> str:
    """Normalize SQL type names."""
    base = re.sub(r"\(.*\)", "", data_type).strip().lower()
    return _SQL_TYPE_MAP.get(base, base)
