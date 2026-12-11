"""JVM ORM parser — JPA / Hibernate entity extraction (text-based, no grammar).

What it does NOT do: compile anything. It reads source text with comments and literals masked
(`source_text`), so it does not see an entity produced by a code generator, an ``orm.xml``
mapping, or an annotation behind a meta-annotation. JPA's single-table subclass without its own
``@Table`` is read as a table of its own name, not as the parent's table. ``@Embeddable`` fields
are not unfolded into the owner. Kotlin body properties are read line by line.

Shared by Java and Kotlin: both use the same ``jakarta.persistence`` /
``javax.persistence`` annotations (``@Entity``, ``@Table``, ``@Id``,
``@Column``, ``@ManyToOne`` …).  Only the field/property SYNTAX differs
(``private String name;`` vs ``val name: String`` / ``var name = ""``), so
column extraction is dispatched per language while entity discovery, inheritance
resolution and FK linking are common.

Detection: a class annotated ``@Entity`` (or ``@Table``) is a table.  The table
name is the ``@Table(name="…")`` value, else the ``@Entity(name="…")`` value, else the class
name — JPA's own default.  Persistent fields become columns; ``static`` and ``transient``
fields are not persisted by JPA and are not columns.  ``@Id`` marks the primary key.  A
``@ManyToOne``/``@OneToOne`` relationship becomes a foreign-key column (``@JoinColumn`` name
or the JPA default ``<field>_id``) pointing at the referenced entity's table; a bare
``<name>Id`` / ``<name>_id`` scalar is also treated as a FK by convention.

Every annotation is read whole, its argument by balanced brackets (ADR-204): reading it up to
the first ``)`` lost 27 of keycloak's 77 tables to ``@NamedQueries({ @NamedQuery(…) })``.

Inheritance: an entity inherits the persistent fields of every ancestor that is
a ``@MappedSuperclass`` or itself an ``@Entity`` (JPA single-table / joined
inheritance), so the extends-chain is walked and merged (child overrides parent
by column name).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo, source_path_of
from ai_council_plugins.data_layer.source_text import (
    Annotation,
    annotations_in,
    argument,
    closing,
    declaration_start,
    leading_annotations,
    masked,
    top_level_split,
)

_JAVA_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
_KOTLIN_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*$", re.MULTILINE)

#: Words that may stand between a declaration's annotations and its keyword.
_MODIFIERS = frozenset({
    "public", "private", "protected", "abstract", "final", "static", "sealed", "open",
    "data", "internal", "inner", "strictfp", "enum", "annotation", "value", "inline",
    "expect", "actual",
})
_CLASS_KEYWORD_RE = re.compile(r"\bclass\s+(\w+)")
# The keyword of the declaration that ends a body-less Kotlin class.
_KOTLIN_DECL_KEYWORD_RE = re.compile(r"\b(?:class|object|interface|fun)\b")

# A Java field after its annotations: ``[modifiers] Type name [= …]``, read on masked text.
_JAVA_FIELD_RE = re.compile(
    r"(?P<mods>(?:(?:public|protected|private|static|final|transient|volatile)\s+)*)"
    r"(?P<type>[\w.]+(?:\s*<.*>)?(?:\s*\[\s*\])*)\s+(?P<name>\w+)\s*(?:=.*)?",
    re.DOTALL,
)
#: Fields JPA does not store: a static belongs to the class, a transient is never written.
_NOT_PERSISTED = frozenset({"static", "transient"})

# A Kotlin constructor property after its annotations (always explicitly typed).
_KOTLIN_CTOR_PROP_RE = re.compile(
    r"(?:(?:private|protected|internal|public|override|open|final)\s+)*"
    r"(?:val|var)\s+(\w+)\s*:\s*([\w.]+(?:<.+>)?\??)",
    re.DOTALL,
)
# A Kotlin body property after its annotations: ``val/var name`` with an OPTIONAL ``: Type``
# and an OPTIONAL ``= initializer`` (the type is inferred from the initializer when omitted).
_KOTLIN_BODY_PROP_RE = re.compile(
    r"(?:(?:private|protected|internal|public|open|final|override|lateinit|const)\s+)*"
    r"(?:val|var)\s+(\w+)\s*"                                                  # 1: name
    r"(?::\s*([\w.]+(?:<[^>]+>)?\??))?"                                        # 2: optional type
    r"(?:\s*=\s*(.+?))?"                                                       # 3: optional initializer
    r"\s*,?\s*$",
)

_TO_ONE = frozenset({"ManyToOne", "OneToOne"})
_TO_MANY = frozenset({"OneToMany", "ManyToMany"})

_JVM_TYPE_MAP: dict[str, str] = {
    "long": "bigint", "integer": "integer", "int": "integer",
    "short": "smallint", "byte": "smallint",
    "string": "varchar", "char": "varchar", "character": "varchar",
    "boolean": "boolean", "uuid": "uuid",
    "double": "float", "float": "float", "bigdecimal": "numeric",
    "biginteger": "bigint",
    "localdate": "date", "localtime": "time",
    "localdatetime": "timestamp", "instant": "timestamp",
    "date": "timestamp", "timestamp": "timestamp", "offsetdatetime": "timestamp",
}

_COLLECTION_PREFIXES = (
    # Java
    "List", "Set", "Collection", "Iterable", "Map", "ArrayList", "HashSet", "HashMap",
    # Kotlin mutable collections + arrays
    "MutableList", "MutableSet", "MutableMap", "MutableCollection", "Array",
)


@dataclass
class _ClassInfo:
    """Everything parsed from one class declaration, before inheritance merge."""

    name: str
    package: str
    is_table: bool                                  # @Entity or @Table present
    table_name: str
    is_mapped_superclass: bool
    parents: list[str]                              # candidate superclass names
    columns: list[ColumnInfo] = field(default_factory=list)
    relations: list[tuple[str, str]] = field(default_factory=list)
    source_path: str = ""


def parse_jvm_orm_files(
    files: list[Path],
    project_path: Path,
    project_id: str,
    language: str,
) -> list[TableInfo]:
    """Parse Java/Kotlin files for JPA / Hibernate entities."""
    ext = ".kt" if language == "kotlin" else ".java"
    src_files = [f for f in files if f.suffix == ext]

    # By simple name, every declaration kept: two entities of one name in two packages are two
    # tables, and a superclass is looked up by the simple name the `extends` clause gives.
    classes: dict[str, list[_ClassInfo]] = {}
    for fp in src_files:
        try:
            source = fp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        package = _extract_package(source, language)
        source_path = source_path_of(fp, project_path)
        for name, signature, ctor, body in _iter_class_units(source, language):
            info = _build_class_info(name, package, signature, ctor, body, language)
            info.source_path = source_path
            classes.setdefault(name, []).append(info)

    tables: list[TableInfo] = []
    relations_of: list[tuple[TableInfo, list[tuple[str, str]]]] = []
    for infos in classes.values():
        for info in infos:
            if not info.is_table:
                continue
            columns, relations = _resolve_with_inheritance(info, classes, set())
            if not columns:
                continue
            table = TableInfo(
                name=info.table_name,
                class_name=info.name,
                class_fqn=_resolve_class_fqn(info.package, info.name, project_id, language),
                columns=columns,
                foreign_keys=[],
                orm="jpa",
                source_path=info.source_path,
            )
            tables.append(table)
            relations_of.append((table, relations))
    _link_foreign_keys(tables, relations_of)
    return tables


def _build_class_info(
    name: str, package: str, signature: str, ctor: str, body: str, language: str,
) -> _ClassInfo:
    annotations = annotations_in(signature)
    names = {a.name for a in annotations}
    is_table = "Entity" in names or "Table" in names
    is_mapped_superclass = "MappedSuperclass" in names
    # Members are read only where inheritance can reach them: the merge starts at a table and
    # climbs only through tables and mapped superclasses, so a plain class's fields are never
    # read. Parsing them anyway was 4.6 s of 11.5 s over keycloak's 8 598 files (2026-10-13).
    columns, relations = (
        _parse_members(ctor, body, language) if is_table or is_mapped_superclass else ([], [])
    )
    return _ClassInfo(
        name=name,
        package=package,
        is_table=is_table,
        table_name=(
            argument(annotations, "Table", "name")
            or argument(annotations, "Entity", "name")
            or name
        ),
        is_mapped_superclass=is_mapped_superclass,
        parents=_parents_from_signature(masked(signature), name, language),
        columns=columns,
        relations=relations,
    )


def _resolve_with_inheritance(
    info: _ClassInfo, classes: dict[str, list[_ClassInfo]], seen: set[int],
) -> tuple[list[ColumnInfo], list[tuple[str, str]]]:
    """Merge a class's own columns/relations with those inherited from every
    ancestor that is a ``@MappedSuperclass`` or an ``@Entity`` (child wins)."""
    if id(info) in seen:
        return [], []
    seen.add(id(info))

    merged_cols: dict[str, ColumnInfo] = {}
    merged_rels: dict[str, tuple[str, str]] = {}
    for parent_name in info.parents:
        parent = _parent(parent_name, info.package, classes)
        if parent is None or not (parent.is_mapped_superclass or parent.is_table):
            continue
        p_cols, p_rels = _resolve_with_inheritance(parent, classes, seen)
        for c in p_cols:
            merged_cols[c.name] = c
        for r in p_rels:
            merged_rels[r[0]] = r
    for c in info.columns:
        merged_cols[c.name] = c
    for r in info.relations:
        merged_rels[r[0]] = r
    return list(merged_cols.values()), list(merged_rels.values())


def _parent(
    name: str, package: str, classes: dict[str, list[_ClassInfo]],
) -> _ClassInfo | None:
    """The class an ``extends`` names: its own package's first, else any of that name."""
    candidates = classes.get(name, [])
    for candidate in candidates:
        if candidate.package == package:
            return candidate
    return candidates[0] if candidates else None


def _parse_members(
    ctor: str, body: str, language: str,
) -> tuple[list[ColumnInfo], list[tuple[str, str]]]:
    if language == "kotlin":
        return _parse_members_kotlin(ctor, body)
    return _parse_members_java(body)


def _parse_members_java(body: str) -> tuple[list[ColumnInfo], list[tuple[str, str]]]:
    """Fields are the statements at the top level of the class body.

    A method body, an initializer block or a nested type is one ``{ … }`` jumped over whole, so
    ``return id;`` inside a method is never mistaken for a field, and an annotation spanning
    lines reaches the field it stands on.
    """
    columns: list[ColumnInfo] = []
    relations: list[tuple[str, str]] = []
    for statement in _top_level_statements(body):
        annotations, rest = leading_annotations(statement)
        match = _JAVA_FIELD_RE.fullmatch(masked(rest).strip())
        if not match or _NOT_PERSISTED & set(match.group("mods").split()):
            continue
        _consume_member(match.group("type"), match.group("name"), annotations, columns, relations)
    return columns, relations


def _top_level_statements(text: str) -> list[str]:
    """The ``;``-terminated statements standing at the top level of ``text``."""
    mask = masked(text)
    statements: list[str] = []
    start = 0
    assigned = False
    i = 0
    while i < len(mask):
        ch = mask[i]
        if ch in "([":
            i = closing(mask, i)
            continue
        if ch == "{":
            end = closing(mask, i)
            if not assigned:
                # A method, an initializer block or a nested type: no field in it or before it.
                start = end
            i = end
            continue
        if ch == "=":
            assigned = True
        elif ch == ";":
            statements.append(text[start:i])
            start = i + 1
            assigned = False
        i += 1
    return statements


def _parse_members_kotlin(
    ctor: str, body: str,
) -> tuple[list[ColumnInfo], list[tuple[str, str]]]:
    """Extract columns/relations from Kotlin constructor + body properties.

    Constructor params are always explicitly typed; body properties may use an
    inferred type (``var address = ""``), inferred from the initializer literal.
    """
    columns: list[ColumnInfo] = []
    relations: list[tuple[str, str]] = []

    for parameter in top_level_split(ctor):
        annotations, rest = leading_annotations(parameter)
        match = _KOTLIN_CTOR_PROP_RE.match(masked(rest).strip())
        if match:
            _consume_member(match.group(2), match.group(1), annotations, columns, relations)

    # Body properties — a depth-tracked line scan so local ``val``s inside function
    # bodies (depth >= 1) are never mistaken for properties. An annotation that opens on one
    # line and closes on another is carried until it closes.
    lines = body.splitlines()
    mask_lines = masked(body).splitlines()
    pending = ""
    depth = 0
    for idx, (line, mask_line) in enumerate(zip(lines, mask_lines, strict=True)):
        if depth == 0 and mask_line.strip():
            text = f"{pending}\n{line}" if pending else line
            annotations, rest = leading_annotations(text)
            if annotations and not rest.strip():
                # Annotations alone — or one still open, whose argument runs to the end: the
                # property they stand on comes on a later line.
                pending = text
            else:
                pending = ""
                match = _KOTLIN_BODY_PROP_RE.match(masked(rest).strip())
                if match and not _has_custom_getter(lines, idx):
                    name, typ, init = match.groups()
                    initializer = rest.split("=", 1)[1].strip() if init else None
                    type_name = typ if typ else _infer_kotlin_type(initializer)
                    _consume_member(type_name, name, annotations, columns, relations)
        depth += mask_line.count("{") - mask_line.count("}")
        depth = max(depth, 0)
    return columns, relations


def _has_custom_getter(lines: list[str], idx: int) -> bool:
    """True when the property at ``lines[idx]`` is computed (custom ``get()``), so it
    has no backing column (e.g. petclinic ``val isNew get() = id == null``)."""
    if "get(" in lines[idx]:
        return True
    for j in range(idx + 1, min(idx + 3, len(lines))):
        nxt = lines[j].strip()
        if not nxt:
            continue
        return nxt.startswith("get(") or nxt.startswith("get ")
    return False


def _infer_kotlin_type(init: str | None) -> str:
    """Best-effort Kotlin type from a property initializer literal."""
    if not init:
        return "String"
    text = init.strip()
    if text.startswith(('"', "'")):
        return "String"
    if re.fullmatch(r"-?\d+[lL]", text):
        return "Long"
    if re.fullmatch(r"-?\d+", text):
        return "Int"
    if re.fullmatch(r"-?\d+\.\d+[fF]?", text):
        return "Double"
    if text in ("true", "false"):
        return "Boolean"
    return "String"  # unknown initializer → varchar default


def _consume_member(
    type_name: str,
    name: str,
    annotations: list[Annotation],
    columns: list[ColumnInfo],
    relations: list[tuple[str, str]],
) -> None:
    """Turn one field into a column and/or a relation, mutating the accumulators."""
    names = {a.name for a in annotations}
    if "Transient" in names:
        return
    ref_class = type_name.split("<")[0].split(".")[-1]
    if names & _TO_MANY:
        return  # collection navigation — the FK lives on the other side
    if names & _TO_ONE:
        fk_col = argument(annotations, "JoinColumn", "name") or f"{name}_id"
        columns.append(ColumnInfo(
            name=fk_col, data_type="bigint", is_primary_key=False, is_nullable=True))
        # Record the referenced class; FK linking resolves it against known tables.
        relations.append((fk_col, ref_class))
        return
    if _is_collection(type_name):
        return
    columns.append(_scalar_column(type_name, name, annotations))


def _scalar_column(type_name: str, name: str, annotations: list[Annotation]) -> ColumnInfo:
    is_pk = any(a.name == "Id" for a in annotations)
    return ColumnInfo(
        name=argument(annotations, "Column", "name") or name,
        data_type=_jvm_type_to_sql(type_name),
        is_primary_key=is_pk,
        is_nullable=not is_pk,
    )


def _link_foreign_keys(
    tables: list[TableInfo],
    relations_of: list[tuple[TableInfo, list[tuple[str, str]]]],
) -> None:
    """Resolve FK references to referenced entities' tables.

    Two sources: explicit to-one relations (``@ManyToOne`` -> referenced class),
    and the ``<name>Id`` / ``<name>_id`` scalar-column naming convention.
    """
    by_class: dict[str, TableInfo] = {}
    for t in tables:
        by_class.setdefault(t.class_name.lower(), t)

    for table, relations in relations_of:
        for fk_col, ref_class in relations:
            ref = by_class.get(ref_class.lower())
            if ref is not None:
                table.foreign_keys.append((fk_col, ref.name, "id"))
        linked_cols = {fk for fk, _, _ in table.foreign_keys}
        for col in table.columns:
            if col.name in linked_cols:
                continue
            base = _fk_base(col.name)
            if base is None:
                continue
            ref = by_class.get(base.lower())
            if ref is not None and ref is not table:
                table.foreign_keys.append((col.name, ref.name, "id"))


def _fk_base(col_name: str) -> str | None:
    if col_name.lower() == "id":
        return None
    if col_name.endswith("Id") and len(col_name) > 2:
        return col_name[:-2]
    if col_name.endswith("_id") and len(col_name) > 3:
        return col_name[:-3]
    return None


# ---------------------------------------------------------------------------
# Class-unit iteration
# ---------------------------------------------------------------------------


def _iter_class_units(source: str, language: str) -> Iterator[tuple[str, str, str, str]]:
    """Yield (class_name, signature, ctor_text, body_text) for each class.

    ``signature`` spans the annotations/modifiers/``class Name`` plus (Kotlin) the
    primary constructor and supertype list, up to the body brace — it carries the
    ``@Entity``/``@Table``/``@MappedSuperclass`` annotations and the extends chain.
    ``ctor_text`` is the Kotlin primary-constructor inner text ("" for Java).
    ``body_text`` is the class body inner text.

    The ``class`` keyword is found on the masked source, so a word in a comment or a string is
    never one; the declaration's start is found by walking BACK over its modifiers and its
    annotations, each with its argument balanced.
    """
    mask = masked(source)
    for match in _CLASS_KEYWORD_RE.finditer(mask):
        name = match.group(1)
        start = declaration_start(mask, match.start(), _MODIFIERS)
        if language == "kotlin":
            yield _kotlin_unit(source, mask, name, start, match.end())
            continue
        brace = mask.find("{", match.end())
        if brace == -1:
            continue
        end = closing(mask, brace)
        yield name, source[start:brace], "", source[brace + 1:end - 1]


def _kotlin_unit(
    source: str, mask: str, name: str, start: int, after_name: int,
) -> tuple[str, str, str, str]:
    i = _skip_ws(mask, after_name)
    if i < len(mask) and mask[i] == "<":
        i = _skip_ws(mask, closing(mask, i))          # optional <TypeParams>
    ctor = ""
    if i < len(mask) and mask[i] == "(":
        end = closing(mask, i)
        ctor = source[i + 1:end - 1]
        i = end
    # A body-less class ends where the next declaration begins — at its annotations.
    next_decl = _KOTLIN_DECL_KEYWORD_RE.search(mask, i)
    limit = declaration_start(mask, next_decl.start(), _MODIFIERS) if next_decl else len(mask)
    brace = mask.find("{", i, limit)
    if brace == -1:
        return name, source[start:limit], ctor, ""
    end = closing(mask, brace)
    return name, source[start:brace], ctor, source[brace + 1:end - 1]


def _parents_from_signature(signature: str, name: str, language: str) -> list[str]:
    """Candidate superclass names from a (masked) class signature.

    Java: the single ``extends X`` superclass. Kotlin: every type named in the
    ``: A(), B`` supertype list (interfaces are harmless — only ancestors that are
    ``@MappedSuperclass``/``@Entity`` are actually inherited from)."""
    if language != "kotlin":
        m = re.search(r"\bextends\s+([\w.]+)", signature)
        return [m.group(1).split(".")[-1]] if m else []
    # Kotlin: strip balanced () and <> to expose the top-level ``: supertypes``.
    stripped = _strip_all_balanced(_strip_all_balanced(signature, "(", ")"), "<", ">")
    idx = stripped.find(f"class {name}")
    tail = stripped[idx + len(f"class {name}"):] if idx >= 0 else stripped
    if ":" not in tail:
        return []
    supers = tail.split(":", 1)[1]
    return [n for n in re.findall(r"[A-Z]\w*", supers) if n != name]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _strip_all_balanced(s: str, open_ch: str, close_ch: str) -> str:
    """Remove every balanced ``open_ch…close_ch`` group from ``s``."""
    out: list[str] = []
    depth = 0
    for ch in s:
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _skip_ws(source: str, i: int) -> int:
    while i < len(source) and source[i].isspace():
        i += 1
    return i


def _is_collection(type_name: str) -> bool:
    base = type_name.split("<")[0].split(".")[-1]
    return base in _COLLECTION_PREFIXES


def _jvm_type_to_sql(type_name: str) -> str:
    # Strip the Kotlin nullable marker before mapping (``Long?`` -> ``Long``).
    base = type_name.split("<")[0].split(".")[-1].rstrip("?")
    if base.endswith("[]"):
        return "bytea" if base[:-2].lower() == "byte" else "jsonb"
    return _JVM_TYPE_MAP.get(base.lower(), "varchar")


def _extract_package(source: str, language: str) -> str:
    regex = _KOTLIN_PACKAGE_RE if language == "kotlin" else _JAVA_PACKAGE_RE
    m = regex.search(source)
    return m.group(1) if m else ""


def _resolve_class_fqn(
    package: str, class_name: str, project_id: str, language: str,
) -> str:
    layer = "kotlin_class" if language == "kotlin" else "java_class"
    if package:
        return f"{project_id}::{layer}/{package}.{class_name}"
    return f"{project_id}::{layer}/{class_name}"
