"""A project's graph data goes in bounded batches, all of it, and nothing of anyone else's (ADR-180).

Measured on the stand before this was written (2026-09-28): deleting a project matched its id
EXACTLY and by no label, so every batch read the whole store (20.4 s) and no batch ever reached
`<id>::overlay/…` — 1.58 million nodes of 18 deleted projects were overlays nobody could delete.
And "Clear analysis data" took the knowledge base with the analysis.

Seeded on a real Neo4j, with the product's own indexes (the session fixture runs
`_ensure_indexes`), and driven through the domain functions graph-service's RPCs call.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.graph_labels import node_type_expr
from ai_council_shared.graph_origin import ANALYSIS_ORIGIN, ORIGIN_PROPERTY
from ai_council_shared.overlays import (
    OVERLAY_AUTHORED,
    branch_overlay_id,
    overlay_prefix,
    task_overlay_id,
)
from graph_service.domain import project_purge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

P1 = "p1"
P10 = "p10"  # an id that merely EXTENDS p1's — a prefix without the separator would take it
P2 = "p2"
BRANCH = branch_overlay_id(P1, "repo-1", "feature/x")
TASK = task_overlay_id(P1, "t-1")
P10_BRANCH = branch_overlay_id(P10, "repo-1", "main")
MARK = {ORIGIN_PROPERTY: ANALYSIS_ORIGIN}


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _code(
    repo: Neo4jRepository, scope: str, count: int, *, label: str = "Class",
    props: dict[str, str] | None = None,
) -> None:
    """Nodes through the product's own write path: `batch_upsert` gives `:Entity` and the index."""
    await repo.batch_upsert(label, [
        {"fqn": f"{scope}::{label.lower()}/{i}",
         "properties": {"project_id": scope, "name": f"{label}{i}", **(props or {})}}
        for i in range(count)
    ])


async def _governed(repo: Neo4jRepository, scope: str) -> None:
    await repo.query(
        "CREATE (:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/k1', project_id: $pid, "
        "title: 'why', created_at: '2026-09-28T10:00:00.123456+00:00'}) "
        "CREATE (:Convention:Entity {fqn: $pid + '::convention/c1', project_id: $pid, "
        "name: 'rule'})",
        pid=scope,
    )


async def _straggler(repo: Neo4jRepository, scope: str, name: str) -> None:
    """A node its writer left without `:Entity` — what the index cannot see."""
    await repo.query(
        "CREATE (:BranchInference {fqn: $fqn, project_id: $pid})",
        fqn=f"{scope}::branch-inference/{name}", pid=scope,
    )


async def _count(repo: Neo4jRepository, cypher: str, **params: Any) -> int:  # noqa: ANN401
    rows = await repo.query(cypher, **params)
    return int(rows[0]["c"])


async def _owned_by(repo: Neo4jRepository, pid: str) -> int:
    """Everything `pid` owns, counted WITHOUT the index — the instrument must not share the
    subject's blind spot."""
    return await _count(
        repo,
        "MATCH (n) WHERE n.project_id = $pid OR n.project_id STARTS WITH $prefix "
        "RETURN count(n) AS c",
        pid=pid, prefix=overlay_prefix(pid),
    )


async def _drain(
    repo: Neo4jRepository, pid: str, scope: project_purge.PurgeScope, batch_size: int,
) -> tuple[int, list[str], project_purge.PurgeBatch]:
    total = 0
    phases: list[str] = []
    for _ in range(1_000):
        batch = await project_purge.purge_batch(repo, pid, scope, batch_size)
        total += batch.deleted
        if batch.done:
            return total, phases, batch
        phases.append(batch.phase)
    pytest.fail(f"the purge of {pid} never reported done")


async def _seed_three_projects(repo: Neo4jRepository) -> None:
    await _code(repo, P1, 7, props=MARK)
    await _governed(repo, P1)
    await _code(repo, BRANCH, 5, props=MARK)
    await _code(repo, TASK, 3, props=MARK)
    await _straggler(repo, P1, "a")
    await _straggler(repo, BRANCH, "b")
    await _code(repo, P10, 4, props=MARK)
    await _code(repo, P10_BRANCH, 2, props=MARK)
    await _straggler(repo, P10, "c")
    await _code(repo, P2, 6, props=MARK)
    # An edge INTO the purged project from a neighbour: the edge goes, the neighbour stays.
    await repo.query(
        "MATCH (a:Entity {fqn: $a}), (b:Entity {fqn: $b}) CREATE (a)-[:DEPENDS_ON]->(b)",
        a=f"{P2}::class/0", b=f"{P1}::class/0",
    )


async def test_a_deleted_project_leaves_nothing_and_takes_nothing_of_its_neighbours(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed_three_projects(graph_repo)
    p1_before = await _owned_by(graph_repo, P1)
    assert p1_before == 7 + 2 + 5 + 3 + 2, "the seed is not what this test reasons about"
    neighbours = {pid: await _owned_by(graph_repo, pid) for pid in (P10, P2)}

    deleted, phases, last = await _drain(graph_repo, P1, "all", batch_size=4)

    assert deleted == p1_before
    assert await _owned_by(graph_repo, P1) == 0
    assert {pid: await _owned_by(graph_repo, pid) for pid in (P10, P2)} == neighbours
    # Phases run in order, each taking its nodes' relationships before its nodes (the seed's one
    # edge, from P2 into P1); the stragglers — invisible to the index — are labelled, and the
    # indexed phases take this project's on the calls after.
    labelled = phases.index("unlabelled")
    assert phases[:labelled] == [
        "base-edges", "base", "base", "base", "overlays", "overlays",
    ], phases
    assert phases[labelled + 1:] == ["base", "overlays"], phases
    assert last == project_purge.PurgeBatch(deleted=0, phase="", done=True)
    # A neighbour's straggler was labelled, not deleted: the invariant graph-service's start
    # restores anyway.
    assert await _count(
        graph_repo, "MATCH (n:BranchInference:Entity {project_id: $p}) RETURN count(n) AS c", p=P10,
    ) == 1


async def test_every_indexed_phase_seeks_rather_than_scans(graph_repo: Neo4jRepository) -> None:
    await _seed_three_projects(graph_repo)
    params = {
        "project_id": P1, "overlay_prefix": overlay_prefix(P1), "batch_size": 10,
        "edge_batch_size": 10,
    }
    for cypher in (
        project_purge.PURGE_BASE_EDGES,
        project_purge.PURGE_OVERLAY_EDGES,
        project_purge.PURGE_ANALYSIS_EDGES,
        project_purge.PURGE_BASE_BATCH,
        project_purge.PURGE_OVERLAYS_BATCH,
        project_purge.PURGE_ANALYSIS_BATCH,
        project_purge.KEPT_AFTER_CLEAR,
        project_purge.DESCRIBE_BASE_SCOPE,
        project_purge.DESCRIBE_OVERLAY_SCOPES,
    ):
        operators = _operators(await graph_repo.explain(cypher, params))
        assert any(op.startswith("NodeIndexSeek") for op in operators), (cypher, operators)
        assert not any("AllNodesScan" in op or "LabelScan" in op for op in operators), (
            cypher, operators,
        )
    listing = _operators(await graph_repo.explain(
        project_purge.LIST_PROJECT_SCOPES, {"overlay_mark": "::overlay/"},
    ))
    assert "NodeIndexScan" in listing and not any("AllNodesScan" in op for op in listing)


def _operators(plan: dict[str, Any]) -> list[str]:
    found = [str(plan.get("operatorType", "")).split("@", 1)[0]]
    for child in plan.get("children") or []:
        found.extend(_operators(child))
    return found


async def test_a_clear_takes_only_what_the_analysis_marked(graph_repo: Neo4jRepository) -> None:
    await _code(graph_repo, P1, 6, props=MARK)                    # this analysis's output
    await _code(graph_repo, P1, 2, label="Function")              # written before the mark
    await _governed(graph_repo, P1)                               # a knowledge entry, a rule
    await graph_repo.query(                                       # a decision option
        "CREATE (:Option:Entity {project_id: $pid, name: 'postgres'})", pid=P1,
    )
    await _code(graph_repo, BRANCH, 3, props=MARK)                # the branch sweep's overlay
    await _code(graph_repo, P2, 4, props=MARK)                    # a neighbour
    kept_expected = 2 + 2 + 1

    deleted, phases, last = await _drain(graph_repo, P1, "analysis", batch_size=4)

    assert deleted == 6
    assert set(phases) == {"analysis"}
    assert (last.done, last.kept, last.kept_authored) == (True, kept_expected, 2)
    # The type through the product's one reading of it: every node of a base graph also carries
    # `:BaseEntity` (ADR-185), and Neo4j lists labels by token, so the first label that is not
    # `Entity` was `BaseEntity` for the two functions (ADR-187).
    left = await graph_repo.query(
        f"MATCH (n) WHERE n.project_id = $pid RETURN {node_type_expr('n')} AS k, "
        "count(*) AS c ORDER BY k", pid=P1,
    )
    assert {row["k"]: row["c"] for row in left} == {
        "Convention": 1, "Function": 2, "KnowledgeEntry": 1, "Option": 1,
    }
    assert await _count(graph_repo, "MATCH (n {project_id: $s}) RETURN count(n) AS c", s=BRANCH) == 3
    assert await _owned_by(graph_repo, P2) == 4


async def test_a_clear_is_refused_for_an_overlay(graph_repo: Neo4jRepository) -> None:
    with pytest.raises(ValueError, match="overlay"):
        await project_purge.purge_batch(graph_repo, BRANCH, "analysis")


async def test_an_overlay_is_torn_down_alone_and_a_base_id_is_refused(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed_three_projects(graph_repo)
    before = {s: await _count(graph_repo, "MATCH (n {project_id: $s}) RETURN count(n) AS c", s=s)
              for s in (P1, BRANCH, TASK)}

    removed = await graph_repo.delete_project_data(TASK)

    assert removed == before[TASK] == 3
    assert await _count(graph_repo, "MATCH (n {project_id: $s}) RETURN count(n) AS c", s=TASK) == 0
    for scope in (P1, BRANCH):
        assert await _count(
            graph_repo, "MATCH (n {project_id: $s}) RETURN count(n) AS c", s=scope,
        ) == before[scope]
    with pytest.raises(ValueError, match="base id"):
        await graph_repo.delete_project_data(P1)
    assert await _owned_by(graph_repo, P1) == sum(before.values()) - before[TASK]


async def test_an_overlay_teardown_never_reads_the_whole_store(
    graph_repo: Neo4jRepository,
) -> None:
    """The branch sweep tears down an overlay for every vanished branch, every hour: on the
    stand 1 200-1 850 calls an hour over 8.7 M nodes. Each call ended with the store-wide
    labelling scan, about a second each, and on 2026-12-03 that garbage took Neo4j's heap
    down. A neighbour's straggler is the witness: only a store-wide scan can label it."""
    await _seed_three_projects(graph_repo)
    unlabelled = "MATCH (n) WHERE NOT n:Entity RETURN count(n) AS c"
    stragglers = await _count(graph_repo, unlabelled)
    assert stragglers == 3, "the seed is not what this test reasons about"

    removed = await graph_repo.delete_project_data(TASK)

    assert removed == 3
    assert await _count(graph_repo, unlabelled) == stragglers


async def test_scopes_are_listed_under_their_project_and_described(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed_three_projects(graph_repo)
    await graph_repo.query(
        f"CREATE (:ReviewVerdict:Entity {{fqn: $fqn, project_id: $s, {OVERLAY_AUTHORED}: 'true'}})",
        fqn=f"{BRANCH}::review/v1", s=BRANCH,
    )

    listed = dict(await project_purge.list_project_scopes(graph_repo))
    # Stragglers are outside the index, and the listing says so in its docstring.
    assert listed == {P1: 7 + 2 + 5 + 3 + 1, P10: 4 + 2, P2: 6}

    described = await project_purge.describe_project_scope(graph_repo, P1)
    assert described.nodes == 7 + 2 + 5 + 3 + 1
    assert described.overlay_nodes == 5 + 3 + 1
    assert described.analysis_nodes == 7 + 5 + 3
    assert described.authored_nodes == 2 + 1   # entry, rule, the review's overlay node
    assert described.last_write.startswith("20") and len(described.last_write) == 19
    assert described.nodes_by_kind == {
        "Class": 15, "KnowledgeEntry": 1, "Convention": 1, "ReviewVerdict": 1,
    }
    with pytest.raises(ValueError, match="overlay"):
        await project_purge.describe_project_scope(graph_repo, BRANCH)


async def test_an_empty_id_is_never_purged(graph_repo: Neo4jRepository) -> None:
    await graph_repo.query("CREATE (:KnowledgeEntry:Entity {fqn: 'orphan', project_id: ''})")
    with pytest.raises(ValueError, match="empty"):
        await project_purge.purge_batch(graph_repo, "", "all")
    assert await _count(graph_repo, "MATCH (n {project_id: ''}) RETURN count(n) AS c") == 1
