"""The JPA parser holds ten times the largest measured project on every axis it grows on (ADR-204).

Three axes, each from `tests/scale_profile` × `HEADROOM`, each in keycloak's own shape — `@Table`
before `@Entity`, a multi-line `@NamedQueries` whose queries hold parentheses — so each run fails
the way keycloak failed (before the fix the parser found none of these tables):

* entity files (`JPA_ENTITY_FILES_LARGEST`, 79) — every one a table, foreign keys linked;
* one file's size (`JAVA_FILE_BYTES_LARGEST`, 187 374 bytes) — the member walk is linear in it;
* classes in the project (`JAVA_CLASSES_LARGEST`, 8 922) with a simple name repeated
  (`JAVA_SIMPLE_NAME_REPEATS_LARGEST`, 48) — the superclass is found in the entity's own package.

What this does NOT hold: the number of FILES at ten times (85 980). The parser reads files one by
one and nothing it keeps grows per file, so the classes axis carries the cross-file cost; the files
axis was measured once instead (2026-10-13: 85 980 small files parsed in 9.8 s, 340 MB on disk —
too heavy to write on every run).
"""

from __future__ import annotations

import time
from pathlib import Path

from ai_council_plugins.data_layer.jvm_orm import parse_jvm_orm_files

from tests.scale_profile import (
    HEADROOM,
    JAVA_CLASSES_LARGEST,
    JAVA_FILE_BYTES_LARGEST,
    JAVA_SIMPLE_NAME_REPEATS_LARGEST,
    JPA_ENTITY_FILES_LARGEST,
)

ENTITIES = JPA_ENTITY_FILES_LARGEST * HEADROOM

#: Seconds for the whole set. The parser is linear in the source it reads; measured on this
#: host after the fix, well under a second — the bound is there to fail a quadratic walk, not to
#: time the machine.
BUDGET_SECONDS = 20.0


def _entity(i: int) -> str:
    previous = (
        f"""
    @ManyToOne(fetch = FetchType.LAZY)
    @JoinColumn(name = "PARENT_ID",
                nullable = true)
    protected Entity{i - 1} parent;
"""
        if i
        else ""
    )
    return f"""package org.keycloak.models.jpa.entities;

import jakarta.persistence.*;

@Table(name="TABLE_{i}")
@Entity
@NamedQueries({{
    @NamedQuery(name="count{i}", query="select count(e) from Entity{i} e"),
    @NamedQuery(name="byName{i}", query="select e from Entity{i} e where lower(e.name) = lower(:name)")
}})
public class Entity{i} {{
    public static final int LIMIT = {i};
    @Id
    @Column(name="ID", length = 36)
    protected String id;

    @Column(name="NAME")
    protected String name;
{previous}
    public String getName() {{
        return name;
    }}
}}
"""


def test_every_entity_of_ten_times_the_largest_project_is_a_table(tmp_path: Path) -> None:
    files = []
    for i in range(ENTITIES):
        path = tmp_path / f"Entity{i}.java"
        path.write_text(_entity(i))
        files.append(path)

    started = time.monotonic()
    tables = parse_jvm_orm_files(files, tmp_path, "p", "java")
    elapsed = time.monotonic() - started

    names = {t.name for t in tables}
    assert len(names) == ENTITIES, f"{len(names)} of {ENTITIES} entities read as tables"
    assert elapsed < BUDGET_SECONDS, f"{ENTITIES} entities took {elapsed:.1f} s"
    by_name = {t.name: t for t in tables}
    last = by_name[f"TABLE_{ENTITIES - 1}"]
    assert {c.name for c in last.columns} == {"ID", "NAME", "PARENT_ID"}
    assert ("PARENT_ID", f"TABLE_{ENTITIES - 2}", "id") in last.foreign_keys


_HEAD = """package org.keycloak.models.jpa.entities;

import jakarta.persistence.*;

@Table(name="BIG")
@Entity
@NamedQueries({
    @NamedQuery(name="count", query="select count(e) from BigEntity e where e.id in (:ids)")
})
public class BigEntity {
    @Id
    @Column(name="ID", length = 36)
    protected String id;
"""


def _member_chunk(k: int) -> str:
    """A persisted field among the things a large class holds around it: a constant, a comment and
    a string carrying brackets, a method with a nested block, a lambda and an anonymous class."""
    return (
        f"\n    // a brace in a comment {{ and a paren (\n"
        f'    @Column(name = "COL_{k}",\n'
        f"            length = 255)\n"
        f"    protected String col{k};\n\n"
        f'    private static final String QUERY_{k} = "select x from Y where a in (:p) and b = \'}}\'";\n\n'
        f"    public String method{k}(String value) {{\n"
        f'        if (value.contains("{{")) {{\n'
        f'            return value.replace("(", "[");\n'
        f"        }}\n"
        f'        Runnable r = () -> {{ System.out.println("col{k};"); }};\n'
        f'        return new Object() {{ public String toString() {{ return "x;"; }} }}.toString();\n'
        f"    }}\n"
    )


def test_a_class_ten_times_the_largest_file_keeps_every_column(tmp_path: Path) -> None:
    size = JAVA_FILE_BYTES_LARGEST * HEADROOM
    parts = [_HEAD]
    written = len(_HEAD)
    k = 0
    while written < size:
        chunk = _member_chunk(k)
        parts.append(chunk)
        written += len(chunk)
        k += 1
    parts.append("}\n")
    path = tmp_path / "BigEntity.java"
    path.write_text("".join(parts))

    started = time.monotonic()
    tables = parse_jvm_orm_files([path], tmp_path, "p", "java")
    elapsed = time.monotonic() - started

    assert [t.name for t in tables] == ["BIG"]
    columns = {c.name for c in tables[0].columns}
    assert columns == {"ID", *(f"COL_{i}" for i in range(k))}, (
        f"{len(columns)} of {k + 1} columns read from a {written:,}-byte class"
    )
    assert elapsed < BUDGET_SECONDS, f"a {written:,}-byte class took {elapsed:.1f} s"


CLASSES = JAVA_CLASSES_LARGEST * HEADROOM
BASES = JAVA_SIMPLE_NAME_REPEATS_LARGEST * HEADROOM
CLASSES_PER_FILE = 100


def _package_sources() -> list[str]:
    """``CLASSES`` declarations, a hundred to a file: a ``@MappedSuperclass Base`` in each of the
    first ``BASES`` packages (one simple name, ``BASES`` times), ``ENTITIES`` entities spread over
    those packages, each extending ``Base``, and plain classes for the rest."""
    files: list[list[str]] = []
    total = 0
    while total < CLASSES:
        pkg = len(files)
        classes: list[str] = []
        if pkg < BASES:
            classes.append(
                f'@MappedSuperclass\nabstract class Base {{\n    @Column(name="BASE_{pkg}")\n'
                f"    protected String base;\n}}\n"
            )
            classes.extend(
                f'@Table(name="TABLE_{e}")\n@Entity\n@NamedQueries({{\n'
                f'    @NamedQuery(name="c{e}", query="select count(e) from Entity{e} e")\n'
                f"}})\nclass Entity{e} extends Base {{\n    @Id\n"
                f'    @Column(name="ID")\n    protected String id;\n}}\n'
                for e in range(pkg, ENTITIES, BASES)
            )
        while len(classes) < CLASSES_PER_FILE and total + len(classes) < CLASSES:
            j = len(classes)
            classes.append(
                f"class Plain{pkg}x{j} extends Base {{\n    private int n{j} = ({j} + 1);\n"
                f"    int get() {{ return n{j}; }}\n}}\n"
            )
        total += len(classes)
        files.append([f"package p{pkg};\n\nimport jakarta.persistence.*;\n\n", *classes])
    return ["".join(f) for f in files]


def test_ten_times_the_largest_class_count_finds_each_superclass_in_its_own_package(
    tmp_path: Path,
) -> None:
    files = []
    for i, source in enumerate(_package_sources()):
        path = tmp_path / f"p{i}" / f"Classes{i}.java"
        path.parent.mkdir()
        path.write_text(source)
        files.append(path)

    started = time.monotonic()
    tables = parse_jvm_orm_files(files, tmp_path, "p", "java")
    elapsed = time.monotonic() - started

    by_name = {t.name: t for t in tables}
    assert len(by_name) == ENTITIES, f"{len(by_name)} of {ENTITIES} entities read as tables"
    wrong = {
        name: sorted(c.name for c in t.columns)
        for name, t in by_name.items()
        if {c.name for c in t.columns} != {"ID", f"BASE_{int(name.split('_')[1]) % BASES}"}
    }
    assert not wrong, f"{len(wrong)} tables inherited another package's Base, e.g. {list(wrong.items())[:2]}"
    assert elapsed < BUDGET_SECONDS, f"{CLASSES} classes took {elapsed:.1f} s"
