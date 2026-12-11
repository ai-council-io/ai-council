"""The batched delivery reads carry their index hints in their TEXT (ADR-169, after ADR-137).

A hint is a property of the query text; a cost estimate is a property of the data, and the data
keeps growing. Both reads below chose the wrong plan when left to the planner, measured on the
stand's big-crm mirror and at ten times big-crm (2026-09-26):

* path resolution, batched through UNWIND, took the ``project_id`` seek and filtered every
  entity of every layer per path — pinned to the TEXT index, each row is a
  ``NodeIndexEndsWithScan``. Since ADR-186 a path is found by its stored spellings first
  (``File(project_id, path)``, pinned too) and the suffix scan is only the fallback;
* the live evaluation may seek its entities by fqn or scan the overlay layers by
  ``project_id`` — the second grows with the branch, not with the question.

And the parent chain must not find the file again by a regex over every fqn — the road that was
86 % of a file's delivery on the stand (1.19 s of 1.38 s) and matched a path as a SUBSTRING.

This file holds the text; `tests/integration/test_rules_for_many_paths_neo4j.py` holds the plan
the text produces on a real Neo4j. A hint without its index is only a notification there
(``dbms.cypher.hints_error`` is false), so neither half proves the other.
"""
from __future__ import annotations

from graph_service.domain import conventions as conv
from graph_service.domain import file_scope
from graph_service.domain.knowledge.counting import TEXT_INDEX_HINT


def test_path_resolution_pins_the_composite_file_index() -> None:
    """A path is looked up by its stored spellings — both predicates on ``File(project_id, path)``."""
    assert "USING INDEX f:File(project_id, path)" in file_scope.PATH_FILES_CYPHER
    assert "f.path IN w.spellings" in file_scope.PATH_FILES_CYPHER


def test_the_modules_of_a_file_are_read_from_the_file() -> None:
    """The module end is unlabelled, so the planner has no index to start at and expands from the file.
    With ``(m:Entity)`` the start was the planner's choice, and on the same graph at ten times the
    largest base it chose the per-path seek of every entity of the project in one run (80 s for 2 000
    paths) and the expansion in another (1.9 s), 2026-10-08. A timing test cannot hold a plan that
    depends on the moment — the text is the only guard, and this is it."""
    for query, start in ((file_scope.PATH_FILES_CYPHER, "f"), (file_scope.PATH_SUFFIX_FILES_CYPHER, "n")):
        assert f"({start})<-[:MAPPED_TO]-(m)" in query
        assert "(m:" not in query, "a label on the module end gives the planner an index to start from"


def test_the_suffix_fallback_pins_the_text_index() -> None:
    assert TEXT_INDEX_HINT in file_scope.PATH_SUFFIX_FILES_CYPHER
    assert "ENDS WITH" in file_scope.PATH_SUFFIX_FILES_CYPHER


def test_the_walk_to_what_holds_an_entity_starts_at_the_entity() -> None:
    """The holder side is unlabelled until the walk binds it; the entity is the only start the
    planner may take, so the text pins it (ADR-186 amendment 2026-10-27)."""
    assert "USING INDEX n:Entity(fqn)" in file_scope.ENTITY_HOLDERS_CYPHER
    assert "MATCH (n:Entity {fqn: $fqn})" in file_scope.ENTITY_HOLDERS_CYPHER


def test_the_live_evaluation_seeks_its_entities_by_fqn() -> None:
    assert "USING INDEX n:Entity(fqn)" in conv.LIVE_QUERY_HEAD
    assert "n.fqn IN $targets" in conv.LIVE_QUERY_HEAD


def test_the_parent_chain_starts_from_resolved_entities_not_a_regex() -> None:
    assert "=~" not in conv._PARENT_CHAIN_CYPHER
    assert "MATCH (f:Entity {fqn: start})" in conv._PARENT_CHAIN_CYPHER
