"""Python ORM parser — SQLAlchemy and Django ORM model extraction."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# Type alias for ORM class parser functions
_ClassParser = Callable[[ast.ClassDef, str], "TableInfo | None"]


@dataclass
class ColumnInfo:
    """Parsed column information."""

    name: str
    data_type: str
    is_primary_key: bool = False
    is_nullable: bool = True
    is_indexed: bool = False
    has_default: bool = False


@dataclass
class TableInfo:
    """Parsed table information."""

    name: str
    class_name: str
    class_fqn: str
    columns: list[ColumnInfo] = field(default_factory=list)
    foreign_keys: list[tuple[str, str, str]] = field(default_factory=list)
    orm: str = "sqlalchemy"
    #: The file that declares the table, relative to the project root — the data layer marks a
    #: table as test code when every file declaring it is test code (ADR-204).
    source_path: str = ""


def source_path_of(path: Path, root: Path) -> str:
    """``path`` relative to the project root, as `TableInfo.source_path` carries it."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def parse_python_orm_files(
    files: list[Path],
    project_path: Path,
    project_id: str,
    module_fqns: dict[str, str],
) -> list[TableInfo]:
    """Parse Python files for ORM model definitions.

    Detects SQLAlchemy (DeclarativeBase, mapped_column, Column)
    and Django ORM (models.Model, models.CharField, etc.) patterns.
    """
    tables: list[TableInfo] = []
    for file_path in files:
        if file_path.suffix != ".py":
            continue
        for table in _parse_single_python_file(file_path, project_path, project_id, module_fqns):
            table.source_path = source_path_of(file_path, project_path)
            tables.append(table)
    return tables


def _parse_single_python_file(
    file_path: Path,
    project_path: Path,
    project_id: str,
    module_fqns: dict[str, str],
) -> list[TableInfo]:
    """Parse a single Python file for ORM model definitions."""
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    if not _has_orm_signals(source):
        return []

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    rel = file_path.relative_to(project_path)
    module_dotted = str(rel.with_suffix("")).replace("/", ".").replace("\\", ".")
    orm_type = _detect_orm_type(source)
    parser = _ORM_PARSERS.get(orm_type)
    if parser is None:
        return []

    tables: list[TableInfo] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        table_info = parser(node, source)
        if table_info is not None:
            table_info.class_fqn = _resolve_class_fqn(
                node.name, module_dotted, project_id, module_fqns,
            )
            table_info.class_name = node.name
            table_info.orm = orm_type
            tables.append(table_info)
    return tables


def _has_orm_signals(source: str) -> bool:
    """Quick check if source contains ORM-related imports."""
    return any(
        kw in source
        for kw in (
            "sqlalchemy",
            "DeclarativeBase",
            "mapped_column",
            "Column(",
            "models.Model",
            "models.CharField",
            "models.IntegerField",
        )
    )


def _detect_orm_type(source: str) -> str:
    """Detect which ORM is used in the source file."""
    if "models.Model" in source and ("django" in source or "models.CharField" in source):
        return "django"
    if any(kw in source for kw in ("sqlalchemy", "DeclarativeBase", "mapped_column")):
        return "sqlalchemy"
    return "unknown"


_SA_TYPE_MAP: dict[str, str] = {
    "String": "varchar",
    "Integer": "integer",
    "Float": "float",
    "Boolean": "boolean",
    "Text": "text",
    "DateTime": "timestamp",
    "Date": "date",
    "Time": "time",
    "Numeric": "numeric",
    "UUID": "uuid",
    "JSONB": "jsonb",
    "JSON": "json",
    "LargeBinary": "bytea",
    "BigInteger": "bigint",
    "SmallInteger": "smallint",
    "Enum": "enum",
}


def _parse_sqlalchemy_class(cls_node: ast.ClassDef, source: str) -> TableInfo | None:
    """Parse a SQLAlchemy declarative model class."""
    if not _inherits_from_base(cls_node, ("Base", "DeclarativeBase", "AbstractBase")):
        return None

    table_name = _extract_tablename(cls_node)
    if not table_name:
        return None

    columns, foreign_keys = _collect_sa_columns(cls_node, source)
    if not columns:
        return None

    return TableInfo(
        name=table_name,
        class_name=cls_node.name,
        class_fqn="",
        columns=columns,
        foreign_keys=foreign_keys,
        orm="sqlalchemy",
    )


def _collect_sa_columns(
    cls_node: ast.ClassDef, source: str,
) -> tuple[list[ColumnInfo], list[tuple[str, str, str]]]:
    """Collect columns and foreign keys from a SQLAlchemy model class body."""
    columns: list[ColumnInfo] = []
    foreign_keys: list[tuple[str, str, str]] = []

    for stmt in cls_node.body:
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            continue
        col_name = _get_assign_target_name(stmt)
        if col_name is None or col_name.startswith("_"):
            continue
        col_info = _parse_sa_column(stmt, col_name, source)
        if col_info:
            columns.append(col_info)
            fk_target = _extract_sa_foreign_key(stmt, source)
            if fk_target:
                ref_table, ref_col = fk_target
                foreign_keys.append((col_name, ref_table, ref_col))

    return columns, foreign_keys


def _parse_django_class(cls_node: ast.ClassDef, source: str) -> TableInfo | None:
    """Parse a Django models.Model class."""
    if not _inherits_from_base(cls_node, ("models.Model", "Model")):
        return None

    table_name = _resolve_django_table_name(cls_node)
    columns, foreign_keys = _collect_django_columns(cls_node, source)

    if not columns:
        return None

    return TableInfo(
        name=table_name,
        class_name=cls_node.name,
        class_fqn="",
        columns=columns,
        foreign_keys=foreign_keys,
        orm="django",
    )


def _extract_django_meta(cls_node: ast.ClassDef) -> tuple[str, str]:
    """Extract (db_table, app_label) from Django model's inner Meta class."""
    for stmt in cls_node.body:
        if not (isinstance(stmt, ast.ClassDef) and stmt.name == "Meta"):
            continue
        db_table = ""
        app_label = ""
        for meta_stmt in stmt.body:
            if not isinstance(meta_stmt, ast.Assign):
                continue
            for target in meta_stmt.targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "db_table":
                    db_table = _get_string_value(meta_stmt.value)
                elif target.id == "app_label":
                    app_label = _get_string_value(meta_stmt.value)
        return db_table, app_label
    return "", ""


def _resolve_django_table_name(cls_node: ast.ClassDef) -> str:
    """Resolve the database table name for a Django model."""
    db_table, app_label = _extract_django_meta(cls_node)
    if db_table:
        return db_table
    prefix = f"{app_label}_" if app_label else ""
    return f"{prefix}{cls_node.name.lower()}"


def _collect_django_columns(
    cls_node: ast.ClassDef, source: str,
) -> tuple[list[ColumnInfo], list[tuple[str, str, str]]]:
    """Collect columns and foreign keys from a Django model class body."""
    columns: list[ColumnInfo] = []
    foreign_keys: list[tuple[str, str, str]] = []

    for stmt in cls_node.body:
        if not isinstance(stmt, ast.Assign):
            continue
        col_name = _get_assign_target_name(stmt)
        if col_name is None or col_name.startswith("_"):
            continue
        col_info = _parse_django_field(stmt, col_name, source)
        if col_info:
            columns.append(col_info)
            fk_target = _extract_django_foreign_key(stmt, source)
            if fk_target:
                foreign_keys.append((col_name, fk_target, "id"))

    return columns, foreign_keys


_DJANGO_TYPE_MAP: dict[str, str] = {
    "CharField": "varchar",
    "TextField": "text",
    "IntegerField": "integer",
    "BigIntegerField": "bigint",
    "SmallIntegerField": "smallint",
    "FloatField": "float",
    "DecimalField": "numeric",
    "BooleanField": "boolean",
    "DateField": "date",
    "DateTimeField": "timestamp",
    "TimeField": "time",
    "UUIDField": "uuid",
    "JSONField": "jsonb",
    "BinaryField": "bytea",
    "EmailField": "varchar",
    "URLField": "varchar",
    "SlugField": "varchar",
    "AutoField": "integer",
    "BigAutoField": "bigint",
    "ForeignKey": "integer",
    "OneToOneField": "integer",
}


def _parse_django_field(
    stmt: ast.Assign, col_name: str, source: str,
) -> ColumnInfo | None:
    """Parse a Django model field assignment."""
    if not isinstance(stmt.value, ast.Call):
        return None

    func_name = _get_call_func_name(stmt.value)
    if not func_name:
        return None

    short_name = func_name.split(".")[-1]
    if short_name not in _DJANGO_TYPE_MAP and short_name not in ("ManyToManyField",):
        return None
    if short_name == "ManyToManyField":
        return None

    data_type = _DJANGO_TYPE_MAP.get(short_name, "unknown")
    is_pk = short_name in ("AutoField", "BigAutoField")
    is_nullable = _has_keyword_value(stmt.value, "null", True)
    has_default = _has_keyword(stmt.value, "default")

    return ColumnInfo(
        name=col_name,
        data_type=data_type,
        is_primary_key=is_pk,
        is_nullable=is_nullable,
        has_default=has_default,
    )


def _extract_django_foreign_key(stmt: ast.Assign, source: str) -> str:
    """Extract target table name from Django ForeignKey/OneToOneField."""
    if not isinstance(stmt.value, ast.Call):
        return ""

    func_name = _get_call_func_name(stmt.value)
    if not func_name:
        return ""

    short_name = func_name.split(".")[-1]
    if short_name not in ("ForeignKey", "OneToOneField"):
        return ""

    if stmt.value.args:
        first_arg = stmt.value.args[0]
        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
            return first_arg.value.lower()
        if isinstance(first_arg, ast.Name):
            return first_arg.id.lower()
    return ""


def _parse_sa_column(
    stmt: ast.Assign | ast.AnnAssign, col_name: str, source: str,
) -> ColumnInfo | None:
    """Parse a SQLAlchemy column from an assignment."""
    value = stmt.value if isinstance(stmt, ast.Assign) else stmt.value
    if value is None:
        annotation = getattr(stmt, "annotation", None)
        if annotation is None:
            return None
        return _parse_sa_mapped_annotation(annotation, col_name)

    if isinstance(value, ast.Call):
        func_name = _get_call_func_name(value)
        if func_name and "mapped_column" in func_name:
            return _parse_sa_mapped_column(value, col_name, stmt)
        if func_name and ("Column" in func_name or "column" in func_name):
            return _parse_sa_legacy_column(value, col_name)
        if func_name and "relationship" in func_name:
            return None

    return None


def _parse_sa_mapped_annotation(annotation: ast.expr, col_name: str) -> ColumnInfo | None:
    """Parse type from Mapped[type] annotation without explicit mapped_column call."""
    ann_str = ast.dump(annotation)
    if "Mapped" not in ann_str:
        return None

    type_name = _extract_mapped_type(annotation)
    if not type_name:
        return None

    sa_type = _python_type_to_sql(type_name)
    is_nullable = "None" in ast.dump(annotation)

    return ColumnInfo(
        name=col_name,
        data_type=sa_type,
        is_nullable=is_nullable,
    )


def _parse_sa_mapped_column(
    call: ast.Call, col_name: str, stmt: ast.Assign | ast.AnnAssign,
) -> ColumnInfo | None:
    """Parse a mapped_column(...) call."""
    data_type = "unknown"

    if call.args:
        first_arg = call.args[0]
        type_name = _get_sa_type_from_arg(first_arg)
        if type_name:
            data_type = _SA_TYPE_MAP.get(type_name, type_name.lower())

    if data_type == "unknown" and isinstance(stmt, ast.AnnAssign) and stmt.annotation:
        type_name = _extract_mapped_type(stmt.annotation)
        if type_name:
            data_type = _python_type_to_sql(type_name)

    is_pk = _has_keyword_value(call, "primary_key", True)
    is_nullable = _has_keyword_value(call, "nullable", True)
    has_default = _has_keyword(call, "default") or _has_keyword(call, "server_default")
    is_indexed = _has_keyword_value(call, "index", True)

    if is_pk:
        is_nullable = False

    return ColumnInfo(
        name=col_name,
        data_type=data_type,
        is_primary_key=is_pk,
        is_nullable=is_nullable,
        is_indexed=is_indexed,
        has_default=has_default,
    )


def _parse_sa_legacy_column(call: ast.Call, col_name: str) -> ColumnInfo | None:
    """Parse a Column(...) call (SQLAlchemy 1.x style)."""
    data_type = "unknown"

    for arg in call.args:
        type_name = _get_sa_type_from_arg(arg)
        if type_name:
            data_type = _SA_TYPE_MAP.get(type_name, type_name.lower())
            break

    is_pk = _has_keyword_value(call, "primary_key", True)
    is_nullable = _has_keyword_value(call, "nullable", True)
    has_default = _has_keyword(call, "default") or _has_keyword(call, "server_default")
    is_indexed = _has_keyword_value(call, "index", True)

    if is_pk:
        is_nullable = False

    return ColumnInfo(
        name=col_name,
        data_type=data_type,
        is_primary_key=is_pk,
        is_nullable=is_nullable,
        is_indexed=is_indexed,
        has_default=has_default,
    )


def _extract_sa_foreign_key(
    stmt: ast.Assign | ast.AnnAssign, source: str,
) -> tuple[str, str] | None:
    """Extract ForeignKey target (table, column) from a column definition."""
    value = stmt.value if isinstance(stmt, ast.Assign) else stmt.value
    if value is None:
        return None

    source_segment = ast.get_source_segment(source, value) or ""
    fk_match = re.search(r'ForeignKey\(["\'](\w+)\.(\w+)["\']\)', source_segment)
    if fk_match:
        return (fk_match.group(1), fk_match.group(2))
    return None


# --- Helpers ---


def _inherits_from_base(cls_node: ast.ClassDef, base_names: tuple[str, ...]) -> bool:
    """Check if class inherits from any of the given base names."""
    for base in cls_node.bases:
        if isinstance(base, ast.Name) and base.id in base_names:
            return True
        if isinstance(base, ast.Attribute):
            full = f"{_attr_to_str(base)}"
            if full in base_names or base.attr in base_names:
                return True
    return False


def _attr_to_str(node: ast.Attribute) -> str:
    if isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    if isinstance(node.value, ast.Attribute):
        return f"{_attr_to_str(node.value)}.{node.attr}"
    return node.attr


def _extract_tablename(cls_node: ast.ClassDef) -> str:
    """Extract __tablename__ from a SQLAlchemy class."""
    for stmt in cls_node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "__tablename__":
                    return _get_string_value(stmt.value)
    return ""


def _get_string_value(node: ast.expr) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _get_assign_target_name(stmt: ast.Assign | ast.AnnAssign) -> str | None:
    if isinstance(stmt, ast.AnnAssign):
        if isinstance(stmt.target, ast.Name):
            return stmt.target.id
        return None
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        target = stmt.targets[0]
        if isinstance(target, ast.Name):
            return target.id
    return None


def _get_call_func_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return _attr_to_str(call.func)
    return ""


def _has_keyword(call: ast.Call, name: str) -> bool:
    return any(kw.arg == name for kw in call.keywords)


def _has_keyword_value(call: ast.Call, name: str, value: object) -> bool:
    for kw in call.keywords:
        if kw.arg == name and isinstance(kw.value, ast.Constant):
            return kw.value.value == value
    return False


def _get_sa_type_from_arg(arg: ast.expr) -> str:
    """Extract SQLAlchemy type name from a positional argument."""
    if isinstance(arg, ast.Name):
        return arg.id
    if isinstance(arg, ast.Call):
        return _get_call_func_name(arg).split(".")[-1]
    if isinstance(arg, ast.Attribute):
        return arg.attr
    return ""


def _extract_mapped_type(annotation: ast.expr) -> str:
    """Extract the inner type from Mapped[type] annotation."""
    if not (
        isinstance(annotation, ast.Subscript)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id == "Mapped"
    ):
        return ""
    # ``annotation`` is now narrowed to ``ast.Subscript`` so ``.slice``
    # is well-typed (the prior boolean indirection lost the narrowing).
    inner = annotation.slice
    if isinstance(inner, ast.Name):
        return inner.id
    if isinstance(inner, ast.BinOp) and isinstance(inner.left, ast.Name):
        return inner.left.id
    if isinstance(inner, ast.Subscript) and isinstance(inner.value, ast.Name):
        return inner.value.id
    return ""


def _python_type_to_sql(type_name: str) -> str:
    """Map Python type names to SQL types."""
    mapping = {
        "str": "varchar",
        "int": "integer",
        "float": "float",
        "bool": "boolean",
        "datetime": "timestamp",
        "date": "date",
        "bytes": "bytea",
        "dict": "jsonb",
        "list": "jsonb",
    }
    return mapping.get(type_name, "unknown")


def _resolve_class_fqn(
    class_name: str,
    module_dotted: str,
    project_id: str,
    module_fqns: dict[str, str],
) -> str:
    """Resolve class FQN using L3 convention."""
    return f"{project_id}::python_class/{module_dotted}.{class_name}"


# Dispatch table: ORM type → class parser function
_ORM_PARSERS: dict[str, _ClassParser] = {
    "sqlalchemy": _parse_sqlalchemy_class,
    "django": _parse_django_class,
}
