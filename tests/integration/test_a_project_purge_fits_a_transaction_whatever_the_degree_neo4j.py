"""A purge batch stays inside one transaction's memory however connected the project is (ADR-180).

The batch used to be bounded by NODES only — ``WITH n LIMIT 5000 DETACH DELETE n`` — while the
transaction pays for every RELATIONSHIP it deletes, about 1 KB each on Neo4j 5.26 (measured
2026-11-27: 980–1 050 bytes per deleted relationship for 1 000 to 200 000 of them). One hub in
the batch was enough: on the stand two projects whose repository was the host's whole
``/projects`` (``CodePackage`` nodes with up to 54 319 relationships) failed every attempt with
``MemoryPoolOutOfMemoryError`` against ``dbms.memory.transaction.total.max`` = 1 GiB, and a
retry failed the same way (``knowledge/note/b62a83cd01c5484fa764b231530cd98a``).

Here the limit is lowered so that the old batch cannot fit a hub of ``HUB_DEGREE`` relationships
(~150 MB) and the edge batch (``EDGE_BATCH_SIZE``, ~20 MB) fits with room to spare — the
broken version answers wrongly on this input, the fixed one has to drain it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.graph_origin import ANALYSIS_ORIGIN, ORIGIN_PROPERTY
from ai_council_shared.overlays import branch_overlay_id, overlay_prefix
from graph_service.domain import overlay_prune, project_purge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.integration.shipped_images import shipped_image

TX_MEMORY_LIMIT = "64m"
HUB_DEGREE = 150_000
#: A created spoke costs its node, its properties and its edge: 20 000 of them did not fit the
#: lowered limit on their own (seen 2026-11-27), 5 000 do.
SEED_CHUNK = 5_000

P1 = "p1"
P2 = "p2"  # the neighbour: none of its nodes and none of its own edges may go
OVERLAY = branch_overlay_id(P1, "repo-1", "feature/hub")


@pytest.fixture(scope="module")
def low_memory_neo4j() -> Generator[Any, None, None]:
    """A Neo4j whose transactions may hold far less than one hub's relationships."""
    pytest.importorskip("testcontainers")
    from testcontainers.community.neo4j import Neo4jContainer

    container = (
        Neo4jContainer(shipped_image("neo4j"))
        .with_env("NEO4J_AUTH", "neo4j/password")
        .with_env("NEO4J_server_memory_heap_initial__size", "768m")
        .with_env("NEO4J_server_memory_heap_max__size", "768m")
        .with_env("NEO4J_dbms_memory_transaction_total_max", TX_MEMORY_LIMIT)
    )
    with container as neo4j:
        asyncio.run(_product_schema(neo4j.get_connection_url()))
        yield neo4j


async def _product_schema(uri: str) -> None:
    # The indexes decide the plan; the purge pins `Entity(project_id)` and must find it ONLINE.
    # Driver opened and closed inside this one `asyncio.run` (knowledge/note/97b4506c…).
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    try:
        with patch("graph_service.repository.settings") as mock_settings:
            mock_settings.neo4j_database = "neo4j"
            await Neo4jRepository(driver=driver)._ensure_indexes()  # noqa: SLF001 - the product's schema is the precondition
        async with driver.session(database="neo4j") as session:
            await session.run("CALL db.awaitIndexes(300)")
    finally:
        await driver.close()


@pytest_asyncio.fixture
async def repo(low_memory_neo4j: Any) -> AsyncGenerator[Neo4jRepository, None]:  # noqa: ANN401 - a testcontainers object
    driver = AsyncGraphDatabase.driver(
        low_memory_neo4j.get_connection_url(), auth=("neo4j", "password"),
    )
    repository = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await _empty(driver)
        try:
            yield repository
        finally:
            await _empty(driver)
            await repository.close()


async def _empty(driver: Any) -> None:  # noqa: ANN401 - the driver
    # One `DETACH DELETE` of everything would not fit this database's transactions either.
    async with driver.session(database="neo4j") as session:
        await session.run(
            "MATCH ()-[r]->() CALL (r) { DELETE r } IN TRANSACTIONS OF 10000 ROWS",
        )
        await session.run("MATCH (n) CALL (n) { DELETE n } IN TRANSACTIONS OF 10000 ROWS")


async def _hub(repo: Neo4jRepository, scope: str, props: dict[str, str]) -> None:
    """A hub and its partner joined by ``HUB_DEGREE`` parallel edges, both nodes of ``scope``.

    Parallel edges rather than spokes, so the input does not depend on the index's order: with
    spokes, a node-bounded batch that happened to take the spokes first deleted the hub's edges
    a few thousand at a time and passed (seen on the old code, 2026-11-27). Here whichever of the
    two nodes a batch takes first carries every edge. Seeded in chunks the lowered limit holds.
    """
    await repo.query(
        "CREATE (h:CodePackage:Entity {fqn: $scope + '::package/hub', project_id: $scope}) "
        "CREATE (p:CodePackage:Entity {fqn: $scope + '::package/partner', project_id: $scope}) "
        "SET h += $props, p += $props",
        scope=scope, props=props,
    )
    for start in range(0, HUB_DEGREE, SEED_CHUNK):
        await repo.query(
            "MATCH (h:Entity {fqn: $scope + '::package/hub'}), "
            "(p:Entity {fqn: $scope + '::package/partner'}) "
            "UNWIND range($a, $b - 1) AS i CREATE (h)-[:IMPORTS]->(p)",
            scope=scope, a=start, b=min(start + SEED_CHUNK, HUB_DEGREE),
        )


async def _neighbour(repo: Neo4jRepository) -> None:
    """P2's own nodes and edge, plus one edge from P2 into P1's hub: that one goes with P1."""
    await repo.query(
        "CREATE (a:Class:Entity {fqn: 'p2::class/a', project_id: $p2}) "
        "CREATE (b:Class:Entity {fqn: 'p2::class/b', project_id: $p2}) "
        "CREATE (a)-[:CALLS]->(b) "
        "WITH a MATCH (h:Entity {fqn: 'p1::package/hub'}) CREATE (a)-[:DEPENDS_ON]->(h)",
        p2=P2,
    )


async def _count(repo: Neo4jRepository, cypher: str, **params: Any) -> int:  # noqa: ANN401
    rows = await repo.query(cypher, **params)
    return int(rows[0]["c"])


async def _left(repo: Neo4jRepository, pid: str) -> tuple[int, int]:
    """Nodes of ``pid`` (base and overlays) and relationships touching them — counted without
    the index, so the instrument does not share the subject's blind spot."""
    nodes = await _count(
        repo,
        "MATCH (n) WHERE n.project_id = $pid OR n.project_id STARTS WITH $prefix "
        "RETURN count(n) AS c",
        pid=pid, prefix=overlay_prefix(pid),
    )
    edges = await _count(
        repo,
        "MATCH (n)-[r]-() WHERE n.project_id = $pid OR n.project_id STARTS WITH $prefix "
        "RETURN count(DISTINCT r) AS c",
        pid=pid, prefix=overlay_prefix(pid),
    )
    return nodes, edges


async def _neighbour_intact(repo: Neo4jRepository) -> bool:
    return await _count(
        repo,
        "MATCH (:Entity {fqn: 'p2::class/a'})-[r:CALLS]->(:Entity {fqn: 'p2::class/b'}) "
        "RETURN count(r) AS c",
    ) == 1


async def _drain(
    repo: Neo4jRepository, pid: str, scope: project_purge.PurgeScope,
) -> tuple[int, int, list[str]]:
    nodes = edges = 0
    phases: list[str] = []
    for _ in range(1_000):
        batch = await project_purge.purge_batch(repo, pid, scope)
        nodes += batch.deleted
        edges += batch.edges_deleted
        if batch.done:
            return nodes, edges, phases
        phases.append(batch.phase)
    pytest.fail(f"the purge of {pid} never reported done")


async def test_a_hub_in_the_base_scope_is_deleted_inside_the_limit(repo: Neo4jRepository) -> None:
    await _hub(repo, P1, {})
    await _neighbour(repo)
    seeded_nodes, seeded_edges = await _left(repo, P1)
    assert (seeded_nodes, seeded_edges) == (2, HUB_DEGREE + 1), (
        "the seed is not what this test reasons about"
    )

    nodes, edges, phases = await _drain(repo, P1, "all")

    assert await _left(repo, P1) == (0, 0)
    assert (nodes, edges) == (seeded_nodes, seeded_edges)
    assert "base-edges" in phases, phases
    assert await _neighbour_intact(repo)


async def test_a_hub_in_an_overlay_is_deleted_inside_the_limit(repo: Neo4jRepository) -> None:
    await _hub(repo, OVERLAY, {})
    seeded_nodes, seeded_edges = await _left(repo, P1)

    nodes, edges, phases = await _drain(repo, P1, "all")

    assert await _left(repo, P1) == (0, 0)
    assert (nodes, edges) == (seeded_nodes, seeded_edges)
    assert "overlays-edges" in phases, phases


async def test_a_clear_of_a_hub_fits_the_limit_and_keeps_the_knowledge(
    repo: Neo4jRepository,
) -> None:
    await _hub(repo, P1, {ORIGIN_PROPERTY: ANALYSIS_ORIGIN})
    await repo.query(
        "CREATE (k:KnowledgeEntry:Entity {fqn: 'p1::knowledge/note/k1', project_id: $p1}) "
        "WITH k MATCH (h:Entity {fqn: 'p1::package/hub'}) CREATE (k)-[:DOCUMENTS]->(h)",
        p1=P1,
    )

    nodes, edges, phases = await _drain(repo, P1, "analysis")

    # The knowledge entry stays; its link to the deleted hub goes with the hub.
    assert await _left(repo, P1) == (1, 0)
    assert (nodes, edges) == (2, HUB_DEGREE + 1)
    assert "analysis-edges" in phases, phases


async def test_an_overlay_prune_of_a_hub_fits_the_limit(repo: Neo4jRepository) -> None:
    """The recompute's prune (`FinishOverlayRecompute`) deleted what no longer differs in ONE
    `DETACH DELETE`. A branch merged back or reverted no longer differs at all, and its whole
    overlay went in one transaction — on the stand an overlay of `pull/38116` holds 278 447
    edges (2026-12-03), so the same wall as the purge, on the hourly road."""
    await _hub(repo, OVERLAY, {"file_path": "keycloak/hub.java"})
    await repo.query(
        "CREATE (s:Class:Entity {fqn: $o + '::class/kept', project_id: $o, "
        "file_path: 'keycloak/kept.java'})",
        o=OVERLAY,
    )

    pruned = await overlay_prune.prune_overlay(
        repo, overlay_id=OVERLAY, keep_paths=["keycloak/kept.java"],
    )

    assert pruned["by_path"] == 2
    assert await _left(repo, P1) == (1, 0)
