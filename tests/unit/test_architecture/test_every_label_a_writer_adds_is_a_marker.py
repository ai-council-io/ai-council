"""Every label a writer adds to a node beside its own type is a registered marker (`MARKER_LABELS`).

WHAT THIS DOES NOT DO, first. It reads the Cypher the product SPELLS: string literals, and the
literal parts of f-strings with every `ai_council_shared.graph_labels` constant they interpolate
resolved to its value. A label chosen at run time (`SET n:{label}` with `label` a variable) is not
seen. A label added any other way than `SET <var>:<Label>` — named in a `CREATE` / `MERGE` pattern
beside the node's type — is not judged: that pattern names the type too, and nothing in the text
says which of its labels is the marker.

## Why

A node's type is read as "its label that is not a marker" (`graph_labels.node_type_expr` in Cypher,
`graph_labels.specific_label` in Python), so the marker registry is what makes a type readable.
ADR-185 put `:BaseEntity` on every base-graph node and did not register it: from then on
`node_type_expr` answered `BaseEntity` for whichever nodes Neo4j lists it first on. Measured
2026-09-30: the code tree's integration tests read a `Directory` and a `Class` as `BaseEntity` on
a fresh store, while the stand — whose label-token order differs — looked healthy. No unit test
could see it, because the registry was complete by the only definition it had: its own list.

So the population here is derived from the writers — every label the product SETs onto a node —
and a writer that starts setting a new one fails this file until the label is registered.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from ai_council_shared import graph_labels
from ai_council_shared.graph_labels import (
    FINDING_LABELS,
    MARKER_LABELS,
    MODULE_LABELS,
    PACKAGE_LABELS,
    marker_for,
)

_ROOT = Path(__file__).resolve().parents[3]

#: Stands for an interpolated value the scan cannot resolve. Not a word character, so it ends a
#: label instead of joining one: `SET n:Entity{clause}` still reads as adding `Entity`.
_UNKNOWN = ""
_SET_LABELS = re.compile(rf"\bSET\s+(?:[A-Za-z_]\w*|{_UNKNOWN})((?::[A-Za-z_]\w*)+)")


def _sources() -> list[Path]:
    roots = [*(_ROOT / "services").glob("*/src"), *(_ROOT / "packages").glob("*/src")]
    return sorted(
        path for root in roots for path in root.rglob("*.py")
        if "node_modules" not in path.parts and "ai_council_proto" not in path.parts
    )


def _registry_value(node: ast.expr) -> str:
    """What an interpolated expression renders to, when it names a `graph_labels` constant."""
    name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
    value = getattr(graph_labels, name, None) if name else None
    return value if isinstance(value, str) else _UNKNOWN


def _rendered(node: ast.JoinedStr) -> str:
    return "".join(
        part.value if isinstance(part, ast.Constant) and isinstance(part.value, str)
        else _registry_value(part.value) if isinstance(part, ast.FormattedValue)
        else _UNKNOWN
        for part in node.values
    )


def _cypher_texts(tree: ast.AST) -> list[tuple[int, str]]:
    """Every string a query could be built from; a string standing alone as a statement (a
    docstring) is left out, because Python discards it and no driver ever receives it."""
    discarded = {
        id(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    in_fstring = {
        id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values
    }
    texts: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            texts.append((node.lineno, _rendered(node)))
        elif (
            isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in discarded and id(node) not in in_fstring
        ):
            texts.append((node.lineno, node.value))
    return texts


def _labels_set(source: str) -> list[tuple[int, str]]:
    return [
        (line, label)
        for line, text in _cypher_texts(ast.parse(source))
        for match in _SET_LABELS.finditer(text)
        for label in match.group(1).split(":")[1:]
    ]


def test_every_label_a_writer_sets_is_a_marker() -> None:
    unregistered = [
        f"{path.relative_to(_ROOT).as_posix()}:{line}: SET …:{label}"
        for path in _sources()
        for line, label in _labels_set(path.read_text(encoding="utf-8"))
        if label not in MARKER_LABELS
    ]
    assert not unregistered, (
        "these writers add a label beside a node's own type that is not in "
        "ai_council_shared.graph_labels.MARKER_LABELS — so node_type_expr / specific_label read it "
        "as the node's type whenever Neo4j lists it first. Register it (and, if every node of a "
        "population carries it, in UNIVERSAL_MARKERS too):\n  " + "\n  ".join(unregistered)
    )


def test_every_marker_the_repository_adds_by_label_is_registered() -> None:
    """The one marker a writer picks at run time: `marker_for(label)` beside a language label
    (`SET n:Entity{marker_clause}`), which the literal scan above sees only as `Entity`."""
    produced = {marker_for(label) for label in PACKAGE_LABELS | MODULE_LABELS | FINDING_LABELS}
    assert produced <= set(MARKER_LABELS), produced - set(MARKER_LABELS)


def test_the_walk_reads_the_writers() -> None:
    # A walk that found nothing passes the assertions above; the product's own `:Entity`
    # writers are the positive control.
    found = {label for path in _sources() for _, label in _labels_set(path.read_text(encoding="utf-8"))}
    assert graph_labels.ENTITY_MARKER in found
    assert graph_labels.BASE_ENTITY_MARKER in found, "the f-string of base_entity_mark went unread"


def test_it_reads_the_shapes_it_exists_for_and_nothing_else() -> None:
    assert _labels_set('Q = "MATCH (n) SET n:Probe RETURN n"\n') == [(1, "Probe")]
    assert [label for _, label in _labels_set('Q = "SET n:Entity:CodePackage, n.x = 1"\n')] == [
        "Entity", "CodePackage",
    ]
    # An interpolated registry constant is read as its value; an unknown value ends the label.
    assert _labels_set('Q = f"SET {v}:{BASE_ENTITY_MARKER}) "\n') == [(1, "BaseEntity")]
    assert _labels_set('Q = f"SET n:Entity{clause} "\n') == [(1, "Entity")]
    assert _labels_set('Q = f"SET n:{label} "\n') == []
    # Properties, maps, removals, prose and non-Cypher SETs are not label writes.
    for text in (
        'Q = "SET n.name = $name, n += $props"\n',
        'Q = "ON CREATE SET d.content = $c"\n',
        'Q = "REMOVE n:Probe"\n',
        'Q = "SET rt_revoked:123 1"\n',
        'def f():\n    """SET n:Probe is how a label is added."""\n',
    ):
        assert _labels_set(text) == [], text
