"""No Cypher in the product reads a node's type as `labels(x)[0]`, and no reader types its own marker list.

WHAT THIS DOES NOT DO, first. It reads string literals — plain strings and the literal parts of
f-strings — so a query assembled from pieces where neither piece holds `labels(x)[0]` whole is not
seen, and it cannot tell what a query does with the value it returns: it refuses the expression
wherever it appears, because no consumer of a node's label here wants a marker. The Python half of
the marker-list check sees a universal marker (`Entity`, `BaseEntity`) compared against or collected
into a literal; a marker reached through a variable, or a type-bearing marker (`Finding` is also an
external finding's own label, `CodePackage` a legitimate filter), is not judged. And it reads the
product (`services/*/src`, `packages/*/src`), not the tests: a test that types nodes by hand is
not seen. Measured 2026-09-30: one did — `test_project_purge_neo4j.py` read `[l IN labels(n) WHERE
l <> 'Entity'][0]` and was red on every fresh store since ADR-185; it reads `node_type_expr` now.

## Why

Every node carries `:Entity` (`ai_council_shared.graph_labels.ENTITY_MARKER` says who writes it),
and Neo4j does not order `labels()`. So `labels(n)[0]` answers `Entity` as often as not. Measured
2026-09-21 on the `ai_council` project: the knowledge-gaps population returned `Entity` as the
first label on 63 608 rows of 63 608, which made every `node_type` in that report the same word.
rag-service had three more reads of the same shape — the node types along a dependency cycle and
the types of a module's children — none of which could reach graph-service's `node_type_expr`,
since it lived in graph-service. It lives in `ai_council_shared.graph_labels` now.

The second shape is the same answer copied by hand: `[l IN labels(n) WHERE NOT l IN ['Entity',
'CodePackage', 'CodeModule', 'Finding']][0]` in the orphan purge, `head([l IN labels(e) WHERE l <>
'Entity'])` in the convention read, `skip = {"Entity", "Base"}` in rag-service. Each was right on the
day it was typed and none learned of `:BaseEntity` (ADR-185), so each could report `BaseEntity` as a
node's type — the purge then counted a deleted file under no counter. A type is read through
`node_type_expr` in Cypher and `specific_label` in Python, which read the registry.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from ai_council_shared.graph_labels import MARKER_LABELS, UNIVERSAL_MARKERS

_ROOT = Path(__file__).resolve().parents[3]
_FIRST_LABEL = re.compile(r"labels\(\s*\w+\s*\)\s*\[\s*0\s*\]")
_LABELS_OF = re.compile(r"labels\(\s*\w+\s*\)")
_QUOTED_MARKER = re.compile(r"""['"](?:""" + "|".join(MARKER_LABELS) + r""")['"]""")
_REGISTRY = "packages/shared/src/ai_council_shared/graph_labels.py"


def _sources() -> list[Path]:
    roots = [*(_ROOT / "services").glob("*/src"), *(_ROOT / "packages").glob("*/src")]
    return sorted(
        path for root in roots for path in root.rglob("*.py")
        if "node_modules" not in path.parts and "ai_council_proto" not in path.parts
    )


def _literal_texts(tree: ast.AST) -> list[tuple[int, str]]:
    """Every string a query could be built from: constants and the literal parts of f-strings.

    A string standing alone as a statement — a docstring above all — is left out. What that also
    subtracts: nothing a driver could receive, because Python discards the value of an expression
    statement; the prose that explains this very defect is exactly such a string.
    """
    discarded = {
        id(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    texts: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in discarded:
            texts.append((node.lineno, node.value))
    return texts


def _first_label_reads(source: str, name: str) -> list[str]:
    return [
        f"{name}:{line}: {' '.join(text.split())[:160]}"
        for line, text in _literal_texts(ast.parse(source))
        if _FIRST_LABEL.search(text)
    ]


def _reads_graph_labels(source: str) -> bool:
    """Whether this module is about a node's LABELS at all — the Python half's precondition.

    `Entity` is our marker label AND the name of a decorator in two of the most popular ORMs
    there are: JPA's `@Entity` and TypeORM's `@Entity`. The data-layer parsers read those out
    of somebody else's source code (`"Entity" in names`, `d.name == "Entity"`), which is the
    same TEXT as the shape this gate exists for and the opposite subject — measured 2026-10-13,
    when ADR-204 rewrote both parsers and this gate went red on two correct lines.

    A module that never writes the word `label` cannot be reading a node's labels, so it is not
    judged. Declared blind spot: a reader that filters a node's labels while never spelling the
    word would go unseen — none does, and every historical shape this gate was built from
    (`skip = {"Entity", "Base"}` over `labels`, the purge's own list, the convention read) spells
    it, because the value comes from `labels()` or from a parameter named for it. The Cypher half
    needs no such precondition: it already requires `labels(x)` in the literal.
    """
    return "label" in source.lower()


def _typed_marker_lists(source: str, name: str) -> list[str]:
    """Where a reader excludes markers from a node's labels with a list it typed itself.

    Cypher: a literal that reads `labels(x)` and quotes a registered marker. Python: a universal
    marker compared against, or collected into a literal — the shape of `name != "Entity"` and
    `skip = {"Entity", "Base"}` — in a module that is about labels (`_reads_graph_labels`).
    """
    tree = ast.parse(source)
    found = [
        f"{name}:{line}: {' '.join(text.split())[:160]}"
        for line, text in _literal_texts(tree)
        if _LABELS_OF.search(text) and _QUOTED_MARKER.search(text)
    ]
    if not _reads_graph_labels(source):
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
        elif isinstance(node, ast.Set | ast.List | ast.Tuple):
            operands = list(node.elts)
        else:
            continue
        if any(
            isinstance(item, ast.Constant) and item.value in UNIVERSAL_MARKERS for item in operands
        ):
            found.append(f"{name}:{node.lineno}: {ast.unparse(node)[:160]}")
    return found


def test_no_reader_types_its_own_marker_list() -> None:
    found: list[str] = []
    for path in _sources():
        relative = path.relative_to(_ROOT).as_posix()
        if relative != _REGISTRY:
            found += _typed_marker_lists(path.read_text(), relative)
    assert not found, (
        "these read a node's type against a marker list typed by hand, which misses every marker "
        "added after it was typed — use ai_council_shared.graph_labels.node_type_expr(alias) in "
        "Cypher and specific_label(labels) in Python:\n  " + "\n  ".join(found)
    )


def test_it_flags_a_typed_marker_list_and_not_the_registry_call() -> None:
    # The three measured shapes, before ADR-185's marker was registered...
    purge = "Q = \"[l IN labels(n) WHERE NOT l IN ['Entity', 'CodePackage']][0] AS label\"\n"
    convention = "Q = \"node_type: head([l IN labels(e) WHERE l <> 'Entity'])\"\n"
    rag = 'def f(labels):\n    skip = {"Entity", "Base"}\n    return [x for x in labels if x not in skip]\n'
    python_compare = 'names = [n for n in labels if n != "BaseEntity"]\n'
    for shape in (purge, convention, rag, python_compare):
        assert _typed_marker_lists(shape, "f.py"), shape
    # ...and what is left alone: a query built by CALLING the registry, a label filter that names
    # no marker, a label test of one node, and the marker named as a fallback value.
    for shape in (
        'Q = "RETURN " + node_type_expr("n") + " AS t"\n',
        "Q = \"head([lbl IN labels(n) WHERE lbl IN $labels])\"\n",
        "Q = \"MATCH (n:Entity) WHERE NOT n:KnowledgeEntry RETURN n\"\n",
        't = specific_label(labels) or "Entity"\n',
    ):
        assert _typed_marker_lists(shape, "f.py") == [], shape


def test_a_foreign_entity_annotation_is_not_a_marker_list() -> None:
    """The ORM parsers' subject is somebody else's `@Entity`, and the same text in ours is not.

    Both halves of a known answer, because excluding a module is exactly how a gate stops
    seeing the defect it exists for. The first two shapes are the live lines from
    `data_layer/jvm_orm.py` and `ts_orm.py` (ADR-204); the third is the same comparison in a
    module that does read a node's labels, and it must still be refused.
    """
    jpa = 'names = {a.name for a in annotations}\nis_table = "Entity" in names\n'
    typeorm = 'entity = next((d for d in decorators if d.name == "Entity"), None)\n'
    assert _typed_marker_lists(jpa, "jvm_orm.py") == []
    assert _typed_marker_lists(typeorm, "ts_orm.py") == []

    # The discriminating control: one word about labels and the SAME comparison is judged.
    ours = 'def kind(labels):\n    return next(n for n in labels if n != "Entity")\n'
    assert _typed_marker_lists(ours, "ours.py"), (
        "the precondition swallowed a real reader — a module that reads a node's labels and "
        "types its own marker list must still be refused"
    )


def test_no_query_reads_the_first_label() -> None:
    found: list[str] = []
    for path in _sources():
        found += _first_label_reads(path.read_text(), path.relative_to(_ROOT).as_posix())
    assert not found, (
        "these read a node's type as labels(x)[0], which is a marker label (`Entity`, …) as often "
        "as not — use ai_council_shared.graph_labels.node_type_expr(alias):\n  " + "\n  ".join(found)
    )


def test_the_walk_reads_the_tree() -> None:
    # A walk that found no files passes the assertion above.
    assert len(_sources()) > 500


def test_it_flags_the_shape_it_exists_for_and_nothing_else() -> None:
    # Controls, both directions: the measured query is refused (a plain string and an f-string
    # part alike); the replacement expression and a comment mentioning the shape are not.
    flagged = 'Q = "RETURN n.fqn AS fqn, labels(n)[0] AS node_type"\n'
    flagged_fstring = 'Q = f"RETURN [x IN nodes(p) | labels(x) [ 0 ]] AS t LIMIT {n}"\n'
    assert _first_label_reads(flagged, "f.py")
    assert _first_label_reads(flagged_fstring, "f.py")

    from ai_council_shared.graph_labels import node_type_expr

    assert _first_label_reads(f'Q = "RETURN {node_type_expr("n")} AS t"\n', "f.py") == []
    assert _first_label_reads("# labels(n)[0] reads a marker\nQ = 'RETURN 1'\n", "f.py") == []
    documented = 'def f():\n    """Never write labels(n)[0]."""\n    return "RETURN 1"\n'
    assert _first_label_reads(documented, "f.py") == []
    # ...while the same text passed ON to something is still judged.
    assert _first_label_reads('run("RETURN labels(n)[0]")\n', "f.py")
