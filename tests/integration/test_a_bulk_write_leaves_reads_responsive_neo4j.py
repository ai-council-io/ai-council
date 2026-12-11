"""On a real Neo4j: a bulk write holds graph-service's loop only in short steps (ADR-190).

The unit half (`tests/unit/test_graph_service/test_a_bulk_write_does_not_hold_the_loop.py`) stands
in for Neo4j, so it cannot see the step of the write the DRIVER computes on graph-service's loop:
packing a statement's parameters in pure Python — 86 ms for the 2 000 rows of an analysis batch,
measured 2026-09-30 in the graph-service container. Here the analysis's own sender writes through
the real servicer and the real repository into a real Neo4j, and the probe reports the CPU time of
the longest step the servicer's loop ran (`tests/graph_service_process.py`).

The positive control is the graph afterwards: every node and edge the sender sent is there, so a
fast loop is not a write that did nothing.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from analysis_worker import storage
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess
from tests.scale_profile import BULK_NODE_WIRE_BYTES
from tests.unit.test_graph_service.test_a_bulk_write_does_not_hold_the_loop import (
    PID,
    _edges,
    _nodes,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

#: One statement of `graph_service.repository.WRITE_STATEMENT_ROWS` rows packs in ~20 ms, the
#: decode of the largest request in ~15 ms; one statement per 2 000-row batch packs in ~86 ms.
LONGEST_STEP_S = 0.06


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    await neo4j.execute_query("MATCH (n) DETACH DELETE n")
    try:
        yield neo4j
    finally:
        await neo4j.execute_query("MATCH (n) DETACH DELETE n")
        await neo4j.close()


async def test_a_bulk_write_holds_the_loop_only_in_short_steps(
    neo4j_container: Neo4jContainer, driver: AsyncDriver,
) -> None:
    nodes = _nodes(4 * storage.BATCH_SIZE, BULK_NODE_WIRE_BYTES)
    # Edges between the nodes just written, so every one has both ends and must land.
    edges = [
        edge.__class__(
            source_fqn=nodes[i].fqn, target_fqn=nodes[i + 1].fqn,
            edge_type=edge.edge_type, properties=edge.properties,
        )
        for i, edge in enumerate(_edges(storage.BATCH_SIZE))
    ]

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ):
        await storage._store_graph(
            PID, nodes, edges, layer_key="L3_metrics", incremental_cleanup_fqns=set(),
        )
        longest, _, _ = graph.finish()

    counted = await driver.execute_query(
        "MATCH (n:Function {project_id: $pid}) RETURN count(n) AS nodes", pid=PID,
    )
    linked = await driver.execute_query(
        "MATCH (:Function {project_id: $pid})-[r:CALLS]->() RETURN count(r) AS edges", pid=PID,
    )
    assert counted.records[0]["nodes"] == len(nodes), (
        "the write did not land — a fast loop proves nothing"
    )
    assert linked.records[0]["edges"] == len(edges)
    assert longest < LONGEST_STEP_S, (
        f"one step of graph-service's loop computed {longest * 1000:.0f} ms, serving nobody else, "
        f"while an analysis wrote {len(nodes)} nodes into Neo4j (bound {LONGEST_STEP_S * 1000:.0f} ms)"
    )
