"""Every Cypher that makes a node an ``:Entity`` also decides whether it is a ``:BaseEntity``.

``:BaseEntity`` is what the knowledge pattern count and link read through their own TEXT index
(``idx_fqn_text_base``). It exists because the shared ``idx_fqn_text_entity`` also holds every
branch overlay: measured 2026-09-29 on the stand, 2.95 of 3.51 million entities were overlay
copies, so ``CONTAINS 'mcp'`` walked 217 157 index entries to find 3 487 base ones and a single
pattern count cost up to 4.4 s. A base node that never got the mark is invisible to that count —
silently: its pattern reports "matches nothing".

The population is DERIVED from the source tree, the same way
``tests/unit/test_architecture/test_every_created_node_carries_entity.py`` derives its own: every
Python expression under ``services/*/src`` and ``packages/*/src`` whose string literals give a
variable ``:Entity`` — in a pattern (``:Label:Entity``) or by ``SET x:Entity`` — must also call
``base_entity_mark("x")`` in the same expression, so the overlay rule keeps one spelling. The few
that need no mark are classified below with the reason.

What this cannot see: a statement assembled from pieces kept in different expressions, or a label
arriving as a parameter. graph-service's startup migration marks anything that slipped past on
the next start and logs how many it had to — a non-zero count there is this gate's blind spot.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]

#: ``SET x:Entity`` or a pattern naming ``x`` with ``:Entity`` among its labels.
_GIVES_ENTITY = re.compile(
    r"\bSET\s+(\w+)\s*:\s*Entity\b|\b(?:MERGE|CREATE)\s*\(\s*(\w+)\s*(?::\s*\w+\s*)*:\s*Entity\b",
)
_CYPHER_COMMENT = re.compile(r"//[^\n]*")

#: file (repo-relative) -> why its ``:Entity`` writes need no base mark.
CLASSIFIED: dict[str, str] = {
    "services/graph-service/src/graph_service/repository.py": (
        "the startup migration labels :Entity on stragglers and then marks the base by "
        "project_id itself, in its own statement"
    ),
    "services/graph-service/src/graph_service/domain/project_purge.py": (
        "labels stragglers of a project that is being deleted, only so the indexed purge "
        "phases can reach them and delete them"
    ),
}


def _sources() -> list[Path]:
    roots = [*(_ROOT / "services").glob("*/src"), *(_ROOT / "packages").glob("*/src")]
    return sorted(
        path for root in roots for path in root.rglob("*.py")
        if "node_modules" not in path.parts and "ai_council_proto" not in path.parts
    )


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _expression_of(node: ast.AST, parents: dict[int, ast.AST]) -> ast.AST:
    """The largest string-building expression a literal belongs to (a chain of ``+``)."""
    while isinstance(parents.get(id(node)), ast.BinOp):
        node = parents[id(node)]
    return node


def _marks_in(expr: ast.AST) -> set[str]:
    return {
        node.args[0].value
        for node in ast.walk(expr)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", "")) == "base_entity_mark"
        and node.args and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }


def _writes() -> list[tuple[str, int, str, set[str]]]:
    found: list[tuple[str, int, str, set[str]]] = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _parents(tree)
        rel = str(path.relative_to(_ROOT))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            parent = parents.get(id(node))
            if isinstance(parent, ast.Expr):
                continue  # a docstring or a bare string: no driver ever receives it
            text = _CYPHER_COMMENT.sub("", node.value)
            for m in _GIVES_ENTITY.finditer(text):
                var = m.group(1) or m.group(2)
                expr = _expression_of(
                    parent if isinstance(parent, ast.JoinedStr) else node, parents,
                )
                found.append((rel, node.lineno, var, _marks_in(expr)))
    return found


_WRITES = _writes()


def test_the_walk_found_the_writers_it_must() -> None:
    """A floor, so a walk that resolves nothing cannot pass by finding nothing."""
    files = {w[0] for w in _WRITES}
    assert "services/graph-service/src/graph_service/queries/__init__.py" in files
    assert "services/review-service/src/review_service/dismissals.py" in files
    assert len(_WRITES) >= 12, _WRITES


@pytest.mark.parametrize(
    ("rel", "line", "var", "marks"), _WRITES, ids=[f"{w[0]}:{w[1]}:{w[2]}" for w in _WRITES],
)
def test_every_entity_write_marks_the_base(rel: str, line: int, var: str, marks: set[str]) -> None:
    if rel in CLASSIFIED:
        assert len(CLASSIFIED[rel].split()) >= 5
        return
    assert var in marks, (
        f"{rel}:{line} makes `{var}` an :Entity without base_entity_mark({var!r}) in the same "
        "expression. A base node without :BaseEntity is invisible to the knowledge pattern "
        "count — add the mark, or classify the file here with the reason it needs none."
    )
