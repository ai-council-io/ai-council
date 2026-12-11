"""What "contains" means in the graph is written once, in `file_scope.CONTENT_EDGES` (ADR-186).

Until ADR-186 the code tree and the breadcrumb walked ``CONTAINS|DEFINES|HAS_METHOD`` while the
convention delivery walked ``CONTAINS|DEFINES`` — two answers to one question, and the difference
was every method in every language: a rule or an entry bound to a method reached no file. Nothing
failed; the delivery simply walked a different graph than the tree drew.

So no module of graph-service may spell a walk over containment itself: a Cypher string that walks
``CONTAINS``, ``DEFINES`` or ``HAS_METHOD`` over a variable length, or lists all three, is built
from `file_scope.CONTENT_EDGES` / `file_scope.contents_walk`. A one-hop ``HAS_METHOD|DEFINES`` —
an entity's own members, which ``explore_entity`` lists — is a different question and is not held.

The population is every string literal of every module of the IMPORTED package (read through the
module's file, so a mutated copy on ``PYTHONPATH`` is what gets read), comments excluded.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import graph_service
from graph_service.domain import conventions, entity, file_scope, tree

_EDGE = r"(?:CONTAINS|DEFINES|HAS_METHOD)"
#: A variable-length walk over any containment edge, or a list naming all three.
_WALK = re.compile(rf"\[:[A-Z_|]*{_EDGE}[A-Z_|]*\*")
_ALL_THREE = re.compile(r"\[:(?=[A-Z_|]*CONTAINS)(?=[A-Z_|]*DEFINES)(?=[A-Z_|]*HAS_METHOD)[A-Z_|]+[\]*]")


def _spells_containment(text: str) -> bool:
    return bool(_WALK.search(text) or _ALL_THREE.search(text))


def _string_literals(source: str) -> list[str]:
    """Every string constant in the module — the pieces of an f-string included, comments not."""
    return [
        node.value for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _package_dir() -> Path:
    source = inspect.getsourcefile(graph_service)
    assert source, "graph_service has no source file to read"
    return Path(source).parent


def test_the_instrument_sees_the_shapes_it_forbids() -> None:
    """The control: the two spellings the defect had, and one it must leave alone."""
    assert _spells_containment("MATCH (f)-[:CONTAINS|DEFINES*0..5]->(target:Entity) ")
    assert _spells_containment("MATCH (parent)-[:CONTAINS|DEFINES|HAS_METHOD]->(child) ")
    assert not _spells_containment("MATCH (n)-[:HAS_METHOD|DEFINES]->(child) ")
    assert _spells_containment(file_scope.contents_walk("s", "t"))


def test_no_module_spells_a_walk_over_containment_itself() -> None:
    offenders = []
    for path in sorted(_package_dir().rglob("*.py")):
        if path.name == "file_scope.py":
            continue
        for literal in _string_literals(path.read_text(encoding="utf-8")):
            if _spells_containment(literal):
                offenders.append(f"{path.relative_to(_package_dir())}: {literal.strip()[:100]}")
    assert not offenders, (
        "these Cypher strings spell containment themselves — build them from "
        "file_scope.CONTENT_EDGES / contents_walk:\n" + "\n".join(offenders)
    )


def test_the_known_readers_are_built_from_the_one_definition() -> None:
    """The positive half: the readers this file exists for still reach the edges through it —
    were one of them rewritten without the edges at all, the scan above would stay green."""
    assert f"-[:{file_scope.CONTENT_EDGES}*0..{file_scope.CONTENT_DEPTH}]->" in conventions._PARENT_CHAIN_CYPHER
    assert f"[:{file_scope.CONTENT_EDGES}*]" in entity.BREADCRUMB_CYPHER
    assert f"[:{file_scope.CONTENT_EDGES}*0.." in tree.TREE_CHAIN_CYPHER
    assert "HAS_METHOD" in file_scope.CONTENT_EDGES
