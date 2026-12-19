"""Every statement of graph-service that writes by an entry's anchors carries a revision's too (ADR-233 BR-D4; BR-4.3b).

A revision stands on its lines by the same ``ANCHORED_IN`` an entry does, and the one visibility rule reads both. A road
that gives an entry's anchor its point, commit, incarnation or end and skips a revision's leaves the revision with no
point (its descendants never see it), pending (only its task reads it), on a dead incarnation, or standing on its line
after its entry is gone. ``tests/integration/test_the_branch_sweep_carries_a_revision_s_anchors_neo4j.py`` holds the
effect of the roads converted; this gate holds the population, so the next road cannot forget.

The population is derived, not listed: every module-level string of ``graph_service`` that names ``KnowledgeEntry``
and ``ANCHORED_IN`` and writes (``SET``, ``DELETE``, ``MERGE``, ``CREATE``, ``REMOVE``), and every one that
``DETACH DELETE``s a ``KnowledgeEntry``. Each must name ``KnowledgeRevision`` — through ``anchors.holds_a_text`` /
``text_by_fqn`` or its own clause — or be named below with why. :data:`AWAITS` only shrinks.

What it cannot see: a statement assembled inside a function, a statement that reads a text's anchors to list them for a
later write (``STALE_ANCHORS``, ``UNPLACED_CYPHER`` — held by the integration test), and a write by an entry's anchors
spelled without the label ``KnowledgeEntry``.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
from pathlib import Path

import graph_service
import pytest

#: Statements that do not carry a revision yet, with the sub-item that converts them.
AWAITS: dict[str, str] = {}

#: Statements that are right to touch the entry alone.
EXEMPT: dict[str, str] = {
    "graph_service.domain.anchors.AT_OBSERVATION_ZERO": (
        "the migration of entries written before branches existed: a revision is written only of an entry already "
        "on its lines, and its anchors carry their written_seq"
    ),
    "graph_service.domain.knowledge.line_edits.HEAD_EDIT_ON_ITS_OWN_LINE_CYPHER": (
        "the head's own anchors after an edit on its line (BR-D3): the text before went to a revision with its "
        "anchors in the same transaction"
    ),
    "graph_service.domain.knowledge.project_scope.RESTRICT_TO_BRANCHES": (
        "narrows one entry, found by its FQN, from project knowledge to branch scope: it changes only the "
        "standing flag, and ANCHORED_IN appears inside project_knowledge()'s predicate, not as a write"
    ),
}

_WRITE = re.compile(r"\b(SET|DELETE|MERGE|CREATE|REMOVE)\b")


def _module_level_names(module: object) -> set[str]:
    """Names the module itself assigns at top level; imported constants belong to their own module."""
    source = inspect.getsourcefile(module)  # type: ignore[arg-type]
    tree = ast.parse(Path(source).read_text(encoding="utf-8")) if source else ast.Module(body=[], type_ignores=[])
    names: set[str] = set()
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else (
            [statement.target] if isinstance(statement, ast.AnnAssign) else []
        )
        names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _statements() -> dict[str, str]:
    found: dict[str, str] = {}
    for info in pkgutil.walk_packages(graph_service.__path__, "graph_service."):
        module = importlib.import_module(info.name)
        for name in _module_level_names(module):
            value = vars(module).get(name)
            if name.startswith("__") or not isinstance(value, str) or "KnowledgeEntry" not in value:
                continue
            by_anchors = "ANCHORED_IN" in value and _WRITE.search(value) is not None
            if by_anchors or "DETACH DELETE" in value:
                found[f"{info.name}.{name}"] = value
    return found


STATEMENTS = _statements()


def test_the_population_is_found() -> None:
    """The derivation reaches the roads it was written for — a sweep, a discard, a draft clear."""
    for known in (
        "graph_service.domain.anchor_points.SETTLE_CYPHER",
        "graph_service.domain.anchors.REANCHOR_ONTO_MERGE",
        "graph_service.domain.anchors.DISCARD_TASK_ENTRIES",
        "graph_service.domain.knowledge.draft_entries._CLEAR_DRAFT_KNOWLEDGE_CYPHER",
    ):
        assert known in STATEMENTS, f"{known} is not derived: the gate is blind"


@pytest.mark.parametrize("where", sorted(STATEMENTS))
def test_a_road_by_an_entry_s_anchors_carries_its_revisions(where: str) -> None:
    carries = "KnowledgeRevision" in STATEMENTS[where]
    if where in AWAITS:
        assert not carries, f"{where} carries revisions now: take it off AWAITS ({AWAITS[where]})"
        return
    if where in EXEMPT:
        return
    assert carries, (
        f"{where} writes by an entry's anchors and leaves a revision's: a revision stands on its lines by the same "
        "ANCHORED_IN (ADR-233 BR-D4). Match the holder with anchors.holds_a_text / text_by_fqn, take the "
        "revisions with a deleted entry, or name it in AWAITS with its item."
    )


def test_the_tables_name_only_statements_that_exist() -> None:
    stale = sorted((set(AWAITS) | set(EXEMPT)) - set(STATEMENTS))
    assert not stale, f"{stale} write by an entry's anchors no more: take them off the table"
