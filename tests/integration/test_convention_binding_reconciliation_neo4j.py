"""Integration: the startup reconciliation against a real Neo4j (ADR-148).

The unit tests drive the planner with a stand-in repository, which cannot contradict the author on
the three things only the database decides: that the write is compare-and-set (a rule edited after
the scan is not overwritten), that the edge sweep reaches every project and spares entity rules,
and that a second start finds nothing. The nodes below are stored the way the legacy writers stored
them — the hash computed WITH the half the pass removes.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from ai_council_shared.content_hash import convention_content_hash
from graph_service.domain.conventions import (
    plan_binding_reconciliation,
    reconcile_convention_bindings,
    write_binding_reconciliation,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

_PID = "reconcile-proj"
_OTHER_PID = "reconcile-proj-2"
_COND = {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "hooks/.*"}]}
_GLOBS = ["scripts/hooks/**"]


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_neo4j(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    yield
    event_loop.run_until_complete(graph_repo.query("MATCH (n) DETACH DELETE n"))


def _hash(scope: str, conditions: dict[str, Any] | None, globs: list[str] | None, name: str) -> str:
    return convention_content_hash(
        name=name, description="d", severity="must", category="architecture",
        scope=scope, binding_conditions=conditions, path_globs=globs,
    )


async def _rule(  # noqa: PLR0913 — one keyword per stored property under test
    repo: Neo4jRepository,
    name: str,
    scope: str,
    conditions: dict[str, Any] | None = None,
    globs: list[str] | None = None,
    *,
    pid: str = _PID,
    edges_to: int = 0,
    deleted: bool = False,
) -> str:
    fqn = f"{pid}::convention/{name}"
    await repo.query(
        "CREATE (c:Convention:Entity {fqn: $fqn, project_id: $pid, name: $name, description: 'd', "
        "severity: 'must', category: 'architecture', scope: $scope, enabled: $enabled, "
        "binding_conditions: $bc, path_globs: $globs, content_hash: $hash, "
        "updated_at: '2026-04-14T06:45:32+00:00', deleted_at: $deleted_at})",
        fqn=fqn, pid=pid, name=name, scope=scope,
        enabled="false" if deleted else "true",
        bc=json.dumps(conditions) if conditions else "",
        globs=json.dumps(globs) if globs else "",
        hash=_hash(scope, conditions, globs, name),
        deleted_at="2026-09-07T11:30:23+00:00" if deleted else None,
    )
    for i in range(edges_to):
        await repo.query(
            "MATCH (c:Convention {fqn: $fqn}) "
            "CREATE (c)-[:APPLIES_TO {bound_by: 'auto'}]->(:Entity {fqn: $target, project_id: $pid})",
            fqn=fqn, target=f"{pid}::file/{name}/{i}", pid=pid,
        )
    return fqn


async def _node(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (c:Convention {fqn: $fqn}) "
        "OPTIONAL MATCH (c)-[r:APPLIES_TO]->() "
        "RETURN properties(c) AS p, count(r) AS edges",
        fqn=fqn,
    )
    assert len(rows) == 1
    return {**dict(rows[0]["p"]), "edges": rows[0]["edges"]}


def test_every_leftover_is_reconciled_and_nothing_else_moves(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    run = event_loop.run_until_complete
    project_with_conditions = run(_rule(graph_repo, "project-with-conditions", "project", _COND))
    deleted_with_conditions = run(_rule(graph_repo, "deleted-with-conditions", "project", _COND, deleted=True))
    entity_with_globs = run(_rule(graph_repo, "entity-with-globs", "entity", _COND, _GLOBS, edges_to=2))
    project_with_edges = run(_rule(graph_repo, "project-with-edges", "project", pid=_OTHER_PID, edges_to=3))
    # Controls — each is a way the pass could over-reach.
    entity_rule = run(_rule(graph_repo, "entity-rule", "entity", _COND, edges_to=2))
    inert_path = run(_rule(graph_repo, "inert-path", "path", _COND))
    empty_object = run(_rule(graph_repo, "empty-object", "project", {"operator": "AND", "conditions": []}))
    before = {fqn: run(_node(graph_repo, fqn)) for fqn in (entity_rule, inert_path, empty_object)}

    outcome = run(reconcile_convention_bindings(graph_repo))

    assert {r.fqn for r in outcome.reconciled} == {
        project_with_conditions, deleted_with_conditions, entity_with_globs,
    }
    assert outcome.edges_dropped == 3
    assert [fqn for fqn, _ in outcome.left_for_author] == [inert_path]

    node = run(_node(graph_repo, project_with_conditions))
    assert (node["binding_conditions"], node["path_globs"]) == ("", "")
    assert node["content_hash"] == _hash("project", None, None, "project-with-conditions")
    # No one edited the rule: a half it never read was taken away.
    assert node["updated_at"] == "2026-04-14T06:45:32+00:00"

    node = run(_node(graph_repo, deleted_with_conditions))
    assert node["binding_conditions"] == ""
    assert node["deleted_at"] == "2026-09-07T11:30:23+00:00"
    assert node["enabled"] == "false"

    node = run(_node(graph_repo, entity_with_globs))
    assert (json.loads(node["binding_conditions"]), node["path_globs"]) == (_COND, "")
    assert node["content_hash"] == _hash("entity", _COND, None, "entity-with-globs")
    assert node["edges"] == 2  # an entity rule binds by its edges

    assert run(_node(graph_repo, project_with_edges))["edges"] == 0
    for fqn, was in before.items():
        assert run(_node(graph_repo, fqn)) == was, f"{fqn} moved"

    # A second start finds nothing to change.
    again = run(reconcile_convention_bindings(graph_repo))
    assert (again.reconciled, again.edges_dropped) == ((), 0)


def test_a_rule_edited_after_the_scan_is_not_overwritten(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    run = event_loop.run_until_complete
    fqn = run(_rule(graph_repo, "edited-meanwhile", "project", _COND))
    rows = run(graph_repo.query(
        "MATCH (c:Convention {fqn: $fqn}) RETURN c.fqn AS fqn, c.project_id AS project_id, "
        "c.name AS name, c.description AS description, c.severity AS severity, "
        "c.category AS category, c.scope AS scope, c.binding_conditions AS binding_conditions, "
        "c.path_globs AS path_globs, c.content_hash AS content_hash",
        fqn=fqn,
    ))
    plan = plan_binding_reconciliation(rows[0])
    assert plan is not None
    # A person rewords the rule between the scan and the write.
    run(graph_repo.query(
        "MATCH (c:Convention {fqn: $fqn}) SET c.description = 'reworded', c.content_hash = 'moved'",
        fqn=fqn,
    ))
    assert run(write_binding_reconciliation(graph_repo, plan)) is False
    node = run(_node(graph_repo, fqn))
    assert (node["description"], node["content_hash"]) == ("reworded", "moved")
    assert json.loads(node["binding_conditions"]) == _COND
