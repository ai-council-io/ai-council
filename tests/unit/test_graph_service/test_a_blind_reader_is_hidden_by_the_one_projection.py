"""A blind reader is hidden from supersession by ONE projection, and every query hears who reads
(ADR-195, R-KR-20).

The known-answer run reads blind; what keeps it blind in graph-service is two facts this gate holds
by reading the source, so a new read cannot reopen the hole without turning it red:

* exactly one place produces the ``contradictions`` column of a knowledge read — the projection —
  and it shows nothing to ``$blind_reading``. A second spelling elsewhere would show a blind reader
  what the first hides;
* every method through which the repository runs Cypher passes the posture, so the projection's
  parameter is never missing from a read that splices it.

The effect itself — a declaration reaching an ordinary reader on every read and a blind one on none —
is pinned against Neo4j in `tests/integration/test_a_blind_reader_is_not_shown_a_supersession_neo4j.py`.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from ai_council_shared.blind_reading import BLIND_READING_PARAM
from graph_service import repository
from graph_service.domain.knowledge.queries import KNOWLEDGE_CONTRADICTIONS_PROJECTION

pytestmark = pytest.mark.requirement("R-KR-20")

_SOURCE = Path(inspect.getsourcefile(repository) or "").parent


def test_one_projection_produces_the_contradictions_a_reader_is_shown() -> None:
    places = [
        f"{path.relative_to(_SOURCE)}:{number}"
        for path in sorted(_SOURCE.rglob("*.py"))
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if "AS contradictions" in line
    ]

    # One place, in the knowledge domain — a module of the package `domain/knowledge/` (RF-2.6).
    assert places == [p for p in places if p.startswith("domain/knowledge/")] and len(places) == 1, places
    assert "AS contradictions" in KNOWLEDGE_CONTRADICTIONS_PROJECTION


def test_the_projection_shows_a_blind_reader_nothing() -> None:
    assert f"NOT ${BLIND_READING_PARAM}" in KNOWLEDGE_CONTRADICTIONS_PROJECTION


def _runs(function: ast.AST) -> list[ast.Call]:
    return [
        node for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run"
    ]


@pytest.mark.parametrize(("owner", "method"), [
    ("_Neo4jTransaction", "query"),
    ("Neo4jRepository", "query"),
    ("Neo4jRepository", "query_readonly"),
    ("Neo4jRepository", "explain"),
])
def test_every_query_method_passes_who_is_reading(owner: str, method: str) -> None:
    tree = ast.parse(Path(inspect.getsourcefile(repository) or "").read_text())
    [cls] = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner]
    [function] = [n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == method]

    runs = _runs(function)
    assert runs, f"{owner}.{method} runs no Cypher"
    for call in runs:
        assert "with_reading_posture(" in ast.unparse(call), f"{owner}.{method}: {ast.unparse(call)}"
