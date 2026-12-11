"""PHP ORM parser — Doctrine entities and Eloquent models (text-based, no grammar).

What it does NOT do: run PHP. It reads source text with PHP's comments and literals masked
(`source_text.masked_php`), so it does not see:

- a Doctrine mapping written as docblock annotations (``/** @ORM\\Column */``, before PHP 8
  attributes) — that is a comment here — nor an XML or YAML mapping;
- a naming strategy: a table without ``#[ORM\\Table(name: …)]`` is the class name in snake_case, a
  column without ``name:`` is the property's name, and a to-one join column without
  ``#[ORM\\JoinColumn(name: …)]`` is ``<property>_id`` — Doctrine's default strategy;
- a type given by a constant of a class other than DBAL's: ``type: Types::NAME`` reads as DBAL's
  own spelling of that type, the constant's name in lower case without ``_MUTABLE``;
- a Doctrine foreign key as a column: it is a foreign key of the table, not one of its columns
  (an Eloquent ``belongsTo`` key is both, as before);
- an Eloquent model that extends another model class (``Authenticatable``) rather than ``Model``;
  its ``$table``, ``$fillable`` or ``$casts`` declared by a parent model or a trait; the explicit
  key argument of a ``belongsTo`` (the key is ``<method>_id``, Laravel's default);
- more than one property per declaration: ``private int $a, $b;`` is read as ``$a``.

Every attribute is read whole and its argument by balanced brackets (ADR-204). The previous
reader matched ``#[ORM\\Column(…)]`` with one pattern that read the argument up to its first ``)``
and expected the property right after it; on big-crm it lost 7 of 75 columns, found 2 of 7 key
columns and named the columns after their properties where the attribute names them
(2026-10-30).

The class a table maps to is named by `l3_metrics._php_names.php_entity_name` — the rule L3 writes
class nodes by — so MAPS_TO reaches a class in the global namespace (``Name@<hash of its path>``)
and one under a braced namespace too.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo, source_path_of
from ai_council_plugins.data_layer.source_text import (
    Annotation,
    closing,
    masked_php,
    php_argument,
    php_declaration_start,
    read_php_attributes,
    string_literal,
    top_level_spans,
)
from ai_council_plugins.l3_metrics._php_names import PhpScope, php_entity_name
from ai_council_plugins.php_namespace import php_file_namespace

# ``class Name``, not ``Foo::class``, ``$x->class`` or ``$class``; ``new class`` is skipped by word.
_CLASS_KEYWORD = re.compile(r"(?<![\w$:>\\])class\s+([A-Za-z_]\w*)")
_CLASS_MODIFIERS = frozenset({"abstract", "final", "readonly"})
_MEMBER_MODIFIERS = r"(?:public|protected|private|var|static|readonly|final|abstract)(?:\(set\))?"
# A method header after its attributes, on masked text: the name and the ``(`` of its parameters.
_FUNCTION = re.compile(rf"\s*(?:{_MEMBER_MODIFIERS}\s+)*function\s+&?\s*([A-Za-z_]\w*)\s*\(")
# A property after its attributes, on masked text — a declaration in a class body or a promoted
# constructor parameter: at least one modifier, an optional type as written, ``$name``, the rest.
_PROPERTY = re.compile(
    rf"\s*(?P<mods>(?:{_MEMBER_MODIFIERS}\s+)+)(?P<type>[^$=;,]*?)\s*"
    r"\$(?P<name>[A-Za-z_]\w*)\s*(?:=(?P<default>.*)|,.*)?\Z",
    re.DOTALL,
)

_TO_ONE = ("ManyToOne", "OneToOne")

# Where a parameter stands in the constructor of Doctrine's mapping attribute, for an argument
# passed by position (ORM 2.x and 3.x agree): Column(name, type, length, precision, scale, unique,
# nullable, …), Table(name, …), JoinColumn(name, referencedColumnName, …), ManyToOne(targetEntity, …).
_COLUMN_NAME, _COLUMN_TYPE, _COLUMN_NULLABLE = 0, 1, 6


@dataclass(frozen=True)
class _PhpClass:
    """One class declaration: its name, its attributes, what stands before its body, its body."""

    name: str
    attributes: list[Annotation]
    header: str
    body: tuple[int, int]


@dataclass(frozen=True)
class _Property:
    """A property of a class, declared in its body or promoted by its constructor."""

    attributes: list[Annotation]
    modifiers: frozenset[str]
    type: str
    name: str
    default: tuple[int, int] | None


@dataclass(frozen=True)
class _Method:
    name: str
    params: tuple[int, int]
    body: tuple[int, int]


@dataclass(frozen=True)
class _Source:
    """One PHP file as the readers see it: its text, its mask, and what names its classes."""

    text: str
    mask: str
    project_id: str
    scope: PhpScope

    def class_fqn(self, name: str) -> str:
        return f"{self.project_id}::php_class/{php_entity_name(self.scope, name)}"

    def span(self, span: tuple[int, int]) -> str:
        return self.text[span[0]:span[1]]


def parse_php_orm_files(files: list[Path], project_path: Path, project_id: str) -> list[TableInfo]:
    """Parse PHP files for Doctrine entities and Eloquent models."""
    tables: list[TableInfo] = []
    for file_path in files:
        if file_path.suffix != ".php":
            continue
        try:
            text = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not _has_php_orm_signals(text):
            continue
        rel_path = source_path_of(file_path, project_path)
        source = _Source(text, masked_php(text), project_id, PhpScope(php_file_namespace(text) or "", path=rel_path))
        for table in _tables_in(source):
            table.source_path = rel_path
            tables.append(table)
    return tables


def _has_php_orm_signals(source: str) -> bool:
    """Whether a file can declare a model at all — a substring test, before anything is masked."""
    return any(kw in source for kw in (
        "extends Model", "ORM\\Entity", "ORM\\Column", "Doctrine\\ORM\\Mapping", "Illuminate\\Database",
    ))


def _tables_in(source: _Source) -> Iterator[TableInfo]:
    eloquent = "Illuminate" in source.text or "$fillable" in source.text or "$table" in source.text
    for cls in _php_classes(source):
        if any(a.name == "Entity" for a in cls.attributes):
            table = _doctrine_table(source, cls)
        elif eloquent and re.search(r"\bextends\s+\\?(?:[\w\\]*\\)?Model\b", cls.header):
            table = _eloquent_table(source, cls)
        else:
            continue
        if table is not None:
            yield table


# ---------------------------------------------------------------------------
# Classes and their members
# ---------------------------------------------------------------------------


def _php_classes(source: _Source) -> Iterator[_PhpClass]:
    mask = source.mask
    for match in _CLASS_KEYWORD.finditer(mask):
        if _word_before(mask, match.start()) == "new":
            continue
        open_at = mask.find("{", match.end())
        if open_at < 0:
            return
        start = php_declaration_start(mask, match.start(), _CLASS_MODIFIERS)
        attributes, _ = read_php_attributes(source.text, mask, start)
        close = closing(mask, open_at)
        yield _PhpClass(match.group(1), attributes, mask[match.end():open_at], (open_at + 1, close - 1))


def _word_before(mask: str, at: int) -> str:
    j = at
    while j > 0 and mask[j - 1].isspace():
        j -= 1
    b = j
    while b > 0 and (mask[b - 1].isalnum() or mask[b - 1] == "_"):
        b -= 1
    return mask[b:j]


def _member_spans(mask: str, start: int, end: int) -> Iterator[tuple[int, int, int]]:
    """The declarations at the top level of a class body: ``(start, end, body_end)`` each.

    A declaration runs from where the previous one ended to its ``;``, or to the ``{`` that opens
    its body — a method's, or a property's hooks — and ``body_end`` is the index past that body's
    ``}`` (``end`` itself when there is none). Brackets are jumped over whole, so an attribute or a
    default holding ``;`` or ``{`` cuts nothing.
    """
    begin = start
    i = start
    while i < end:
        ch = mask[i]
        if ch in "([":
            i = closing(mask, i)
            continue
        if ch == "{":
            body_end = closing(mask, i)
            yield begin, i, body_end
            begin = i = body_end
            continue
        if ch == ";":
            yield begin, i, i
            begin = i + 1
        i += 1


def _class_members(source: _Source, cls: _PhpClass) -> tuple[list[_Property], list[_Method]]:
    properties: list[_Property] = []
    methods: list[_Method] = []
    for start, end, body_end in _member_spans(source.mask, *cls.body):
        attributes, after = read_php_attributes(source.text, source.mask, start)
        method = _FUNCTION.match(source.mask, after, end)
        if method is not None:
            params_open = method.end() - 1
            body = (end + 1, body_end - 1) if body_end > end else (end, end)
            methods.append(_Method(method.group(1), (params_open + 1, closing(source.mask, params_open) - 1), body))
            continue
        prop = _property(source, attributes, after, end)
        if prop is not None:
            properties.append(prop)
    constructor = next((m for m in methods if m.name.lower() == "__construct"), None)
    if constructor is not None:
        properties.extend(_promoted(source, constructor))
    return properties, methods


def _property(source: _Source, attributes: list[Annotation], start: int, end: int) -> _Property | None:
    match = _PROPERTY.match(source.mask, start, end)
    if match is None:
        return None
    default = (match.start("default"), match.end("default")) if match.group("default") is not None else None
    return _Property(
        attributes=attributes,
        modifiers=frozenset(re.sub(r"\(set\)", "", match.group("mods")).split()),
        type=match.group("type").strip(),
        name=match.group("name"),
        default=default,
    )


def _promoted(source: _Source, constructor: _Method) -> Iterator[_Property]:
    """Constructor parameters that declare a property (they carry a visibility or ``readonly``)."""
    for start, end in top_level_spans(source.mask, *constructor.params):
        attributes, after = read_php_attributes(source.text, source.mask, start)
        prop = _property(source, attributes, after, end)
        if prop is not None:
            yield prop


# ---------------------------------------------------------------------------
# Doctrine
# ---------------------------------------------------------------------------


def _doctrine_table(source: _Source, cls: _PhpClass) -> TableInfo | None:
    properties, _ = _class_members(source, cls)
    columns: list[ColumnInfo] = []
    foreign_keys: list[tuple[str, str, str]] = []
    for prop in properties:
        if "static" in prop.modifiers:
            continue
        names = {a.name for a in prop.attributes}
        if names.intersection(_TO_ONE):
            foreign_key = _doctrine_foreign_key(prop)
            if foreign_key is not None:
                foreign_keys.append(foreign_key)
        elif "Column" in names or "Id" in names:
            columns.append(_doctrine_column(prop))
    if not columns:
        return None
    return TableInfo(
        name=_string_argument(cls.attributes, "Table", "name", position=0) or _to_snake_case(cls.name),
        class_name=cls.name,
        class_fqn=source.class_fqn(cls.name),
        columns=columns,
        foreign_keys=foreign_keys,
        orm="doctrine",
    )


def _doctrine_column(prop: _Property) -> ColumnInfo:
    is_pk = any(a.name == "Id" for a in prop.attributes)
    declared = _doctrine_type(php_argument(prop.attributes, "Column", "type", _COLUMN_TYPE))
    nullable = (
        _nullable_type(prop.type)
        or php_argument(prop.attributes, "Column", "nullable", _COLUMN_NULLABLE) == "true"
    )
    return ColumnInfo(
        name=_string_argument(prop.attributes, "Column", "name", _COLUMN_NAME) or prop.name,
        data_type=_doctrine_type_to_sql(declared) if declared else _php_type_to_sql(_base_type(prop.type)),
        is_primary_key=is_pk,
        is_nullable=nullable and not is_pk,
    )


def _doctrine_type(expression: str | None) -> str | None:
    """A column's declared type: ``'string'``, or ``Types::STRING`` — DBAL names its types after
    the constant, lower case, with ``_MUTABLE`` dropped (``DATETIME_MUTABLE = 'datetime'``)."""
    if expression is None:
        return None
    literal = string_literal(expression)
    if literal is not None:
        return literal
    constant = re.fullmatch(r"\\?(?:[\w\\]*\\)?Types::([A-Z][A-Z0-9_]*)", expression)
    return constant.group(1).lower().removesuffix("_mutable") if constant else None


def _doctrine_foreign_key(prop: _Property) -> tuple[str, str, str] | None:
    """``(column, referenced table, referenced column)``; ``None`` when nothing names the target."""
    relation = next(a.name for a in prop.attributes if a.name in _TO_ONE)
    target = (
        _class_argument(php_argument(prop.attributes, relation, "targetEntity", position=0))
        or _base_type(prop.type)
    )
    if not target:
        return None
    return (
        _string_argument(prop.attributes, "JoinColumn", "name", position=0) or f"{prop.name}_id",
        _to_snake_case(target),
        _string_argument(prop.attributes, "JoinColumn", "referencedColumnName", position=1) or "id",
    )


def _class_argument(expression: str | None) -> str | None:
    """The short class name an argument gives: ``User::class``, or the string ``'App\\User'``."""
    if expression is None:
        return None
    literal = string_literal(expression)
    name = literal if literal is not None else expression.removesuffix("::class")
    short = name.rsplit("\\", 1)[-1].strip()
    return short if re.fullmatch(r"[A-Za-z_]\w*", short) else None


def _string_argument(
    attributes: list[Annotation], name: str, key: str, position: int | None = None,
) -> str | None:
    expression = php_argument(attributes, name, key, position)
    return string_literal(expression) if expression is not None else None


def _base_type(written: str) -> str:
    """The class or scalar a property's type names: ``?\\Ns\\T`` and ``T|null`` → ``T``."""
    for part in re.split(r"[|&]", written.lstrip("?")):
        name = part.strip().strip("()").rsplit("\\", 1)[-1]
        if name and name.lower() != "null":
            return name
    return ""


def _nullable_type(written: str) -> bool:
    return written.startswith("?") or "null" in {p.strip().lower() for p in re.split(r"[|&]", written)}


# ---------------------------------------------------------------------------
# Eloquent
# ---------------------------------------------------------------------------


def _eloquent_table(source: _Source, cls: _PhpClass) -> TableInfo:
    properties, methods = _class_members(source, cls)
    declared = {p.name: p for p in properties if p.default is not None}
    table = declared.get("table")
    columns = _eloquent_columns(source, declared)
    foreign_keys: list[tuple[str, str, str]] = []
    for method in methods:
        # On the mask: a `belongsTo` in a comment or a string is not the method's relation.
        related = re.search(r"\bbelongsTo\s*\(\s*\\?(?:[\w\\]*\\)?(\w+)::class", source.mask[slice(*method.body)])
        if related is not None:
            fk_col = f"{_to_snake_case(method.name)}_id"
            columns.append(ColumnInfo(name=fk_col, data_type="integer"))
            foreign_keys.append((fk_col, _pluralize_snake(related.group(1)), "id"))
    return TableInfo(
        name=(_default_string(source, table) if table else None) or _pluralize_snake(cls.name),
        class_name=cls.name,
        class_fqn=source.class_fqn(cls.name),
        columns=columns,
        foreign_keys=foreign_keys,
        orm="eloquent",
    )


def _eloquent_columns(source: _Source, declared: dict[str, _Property]) -> list[ColumnInfo]:
    """``$fillable`` as columns, typed by ``$casts``, after the ``id`` Eloquent always has."""
    fillable = declared.get("fillable")
    casts_of = declared.get("casts")
    casts = dict(_array_pairs(source, casts_of)) if casts_of else {}
    columns = [ColumnInfo(name="id", data_type="integer", is_primary_key=True, is_nullable=False)]
    for name in _array_strings(source, fillable) if fillable else []:
        cast = casts.get(name)
        columns.append(ColumnInfo(name=name, data_type=_php_cast_to_sql(cast) if cast else "unknown"))
    return columns


def _default_string(source: _Source, prop: _Property) -> str | None:
    return string_literal(source.span(prop.default)) if prop.default else None


def _array_strings(source: _Source, prop: _Property) -> list[str]:
    """The string elements of an array default, ``['a', 'b']`` — a comment in it holds none."""
    return [value for _, value in _literals_in(source, prop) if value]


def _array_pairs(source: _Source, prop: _Property) -> list[tuple[str, str]]:
    """The ``'key' => 'value'`` string pairs of an array default."""
    pairs: list[tuple[str, str]] = []
    if prop.default is None:
        return pairs
    for a, b in top_level_spans(source.mask, *_array_body(source, prop.default)):
        literals = [v for _, v in _literals_at(source, a, b)]
        if len(literals) == 2 and "=>" in source.mask[a:b]:
            pairs.append((literals[0], literals[1]))
    return pairs


def _literals_in(source: _Source, prop: _Property) -> list[tuple[int, str]]:
    return _literals_at(source, *_array_body(source, prop.default)) if prop.default else []


def _array_body(source: _Source, default: tuple[int, int]) -> tuple[int, int]:
    open_at = source.mask.find("[", *default)
    return (open_at + 1, closing(source.mask, open_at) - 1) if open_at >= 0 else (default[1], default[1])


def _literals_at(source: _Source, start: int, end: int) -> list[tuple[int, str]]:
    """The quoted strings standing in ``[start, end)`` — found on the mask, read from the text."""
    found: list[tuple[int, str]] = []
    for match in re.finditer(r"(['\"])( *)\1", source.mask[start:end]):
        at = start + match.start()
        found.append((at, source.text[at + 1:start + match.end() - 1]))
    return found


# --- Helpers ---


_PHP_TYPE_MAP: dict[str, str] = {
    "int": "integer",
    "string": "varchar",
    "float": "float",
    "bool": "boolean",
    "DateTime": "timestamp",
    "DateTimeImmutable": "timestamp",
    "DateTimeInterface": "timestamp",
    "array": "jsonb",
}


def _php_type_to_sql(type_name: str) -> str:
    return _PHP_TYPE_MAP.get(type_name, "unknown")


_DOCTRINE_TYPE_MAP: dict[str, str] = {
    "string": "varchar",
    "ascii_string": "varchar",
    "text": "text",
    "integer": "integer",
    "smallint": "smallint",
    "bigint": "bigint",
    "boolean": "boolean",
    "float": "float",
    "decimal": "numeric",
    "date": "date",
    "date_immutable": "date",
    "datetime": "timestamp",
    "datetime_immutable": "timestamp",
    "datetimetz": "timestamp",
    "datetimetz_immutable": "timestamp",
    "time": "time",
    "time_immutable": "time",
    "json": "jsonb",
    "array": "jsonb",
    "blob": "bytea",
    "binary": "bytea",
    "guid": "uuid",
}


def _doctrine_type_to_sql(type_name: str) -> str:
    return _DOCTRINE_TYPE_MAP.get(type_name.lower(), type_name.lower())


def _php_cast_to_sql(cast_name: str) -> str:
    mapping = {
        "integer": "integer",
        "int": "integer",
        "string": "varchar",
        "boolean": "boolean",
        "bool": "boolean",
        "float": "float",
        "double": "float",
        "datetime": "timestamp",
        "date": "date",
        "array": "jsonb",
        "json": "jsonb",
    }
    return mapping.get(cast_name.lower(), cast_name.lower())


def _to_snake_case(name: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", s1).lower()


def _pluralize_snake(name: str) -> str:
    snake = _to_snake_case(name)
    if snake.endswith("s"):
        return snake
    if snake.endswith("y"):
        return snake[:-1] + "ies"
    return snake + "s"
