"""On a real Neo4j: a full layer store leaves one node per (label, fqn), whatever the graph held before.

A layer store sends its node batches several at a time (`NODE_BATCH_CONCURRENCY`), and a MERGE is
race-free only under a uniqueness constraint, which the graph does not have. Before node identity
(ADR-197) a layer could send one entity in two rows; when the rows landed in two concurrent batches,
both MERGEs created a node. Measured on the stand 2026-10-06, after the first full analyses on the
new code: huge-crm's 251 column fqns held 773 nodes, northwind-dwh's one directory held two. Every later
MERGE matched all of them and kept them alive, and the store's diff cleanup compares fqns — a twin
of a live fqn is never stale, so no analysis ever removed one.

* twins of a fqn the run writes again collapse to one node, which keeps its edges — the twin another
  writer points at (a knowledge entry's `DOCUMENTS`) is the one that stays;
* twins of a fqn the run no longer writes go with the rest of the stale nodes;
* a node that was never twinned keeps its identity — the store collapsed, it did not rebuild;
* the store says how many twins it removed.

Seen red on the store that read fqns into a set: three nodes of the live column stayed.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import EdgeData, NodeData
from analysis_worker import node_sweep, storage
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "44444444-4444-4444-4444-444444444444"
TABLE = f"{PID}::table/accounts"
TWINNED = f"{PID}::column/accounts.id"
GONE = f"{PID}::column/accounts.legacy"
SINGLE = f"{PID}::column/accounts.name"

_PLANT: LiteralString = (
    "CREATE (t:Entity:BaseEntity:Table {fqn: $table, project_id: $pid, name: 'accounts'}) "
    "WITH t UNWIND [$twinned, $twinned, $twinned, $gone, $gone, $single] AS fqn "
    "CREATE (t)-[:HAS_COLUMN]->(:Entity:BaseEntity:Column {fqn: fqn, project_id: $pid})"
)

#: One twin carries a knowledge link: the store writes its own edges to every twin (the edge's MATCH
#: by fqn reaches all of them), so only another writer's edge tells the twins apart.
_DOCUMENT_ONE_TWIN: LiteralString = (
    "MATCH (c:Column {fqn: $twinned}) WITH c LIMIT 1 "
    "CREATE (:Entity:BaseEntity:KnowledgeEntry {fqn: $pid + '::knowledge/note/accounts', project_id: $pid})"
    "-[:DOCUMENTS]->(c)"
)


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    await neo4j.execute_query("MATCH (n) DETACH DELETE n")
    try:
        yield neo4j
    finally:
        await neo4j.execute_query("MATCH (n) DETACH DELETE n")
        await neo4j.close()


async def _scalar(driver: AsyncDriver, cypher: LiteralString, **params: Any) -> Any:  # noqa: ANN401
    result = await driver.execute_query(cypher, **params)
    return result.records[0][0]


async def test_a_full_store_collapses_twins_of_the_entities_it_writes(
    neo4j_container: Neo4jContainer, driver: AsyncDriver, caplog: pytest.LogCaptureFixture,
) -> None:
    await driver.execute_query(_PLANT, pid=PID, table=TABLE, twinned=TWINNED, gone=GONE, single=SINGLE)
    await driver.execute_query(_DOCUMENT_ONE_TWIN, pid=PID, twinned=TWINNED)
    count = "MATCH (n:Column {project_id: $pid, fqn: $fqn}) RETURN count(n)"
    assert await _scalar(driver, count, pid=PID, fqn=TWINNED) == 3, "the graph as the old writer left it"
    single_id = await _scalar(driver, "MATCH (n:Column {fqn: $fqn}) RETURN elementId(n)", fqn=SINGLE)

    nodes = [
        NodeData(fqn=TABLE, label="Table", properties={"name": "accounts"}),
        NodeData(fqn=TWINNED, label="Column", properties={"name": "id"}),
        NodeData(fqn=SINGLE, label="Column", properties={"name": "name"}),
    ]
    edges = [
        EdgeData(source_fqn=TABLE, target_fqn=TWINNED, edge_type="HAS_COLUMN", properties={}),
        EdgeData(source_fqn=TABLE, target_fqn=SINGLE, edge_type="HAS_COLUMN", properties={}),
    ]
    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ), caplog.at_level(logging.INFO, logger=node_sweep.logger.name):
        await storage._store_graph(PID, nodes, edges, layer_key="data_layer")

    assert await _scalar(driver, count, pid=PID, fqn=TWINNED) == 1, "twins of a live entity collapse to one"
    assert await _scalar(driver, count, pid=PID, fqn=GONE) == 0, "twins of a gone entity go with the stale"
    assert await _scalar(
        driver, "MATCH (:Table {fqn: $t})-[r:HAS_COLUMN]->(:Column {fqn: $c}) RETURN count(r)", t=TABLE, c=TWINNED,
    ) == 1, "the node that stays keeps its edge, and the store does not draw a second one"
    assert await _scalar(
        driver, "MATCH (:KnowledgeEntry)-[:DOCUMENTS]->(c:Column {fqn: $c}) RETURN count(c)", c=TWINNED,
    ) == 1, "the twin a knowledge entry documents is the one that stays — the link is not lost with a twin"
    assert await _scalar(
        driver, "MATCH (n:Column {fqn: $fqn}) RETURN elementId(n)", fqn=SINGLE,
    ) == single_id, "a node that was never twinned is the same node"
    [line] = [r.getMessage() for r in caplog.records if "twin" in r.getMessage()]
    assert "removed 2 twin Column nodes" in line and "1 entity" in line, line
