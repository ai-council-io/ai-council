"""On a real Neo4j: while a layer is re-stored, a file never reads as having nothing in it.

Measured 2026-09-30 on the stand: the store of a layer deleted every edge of the kinds the layer
owns before writing the layer again — L3 (`DEFINES`, `HAS_METHOD`, …) was absent for ~95 s of every
keycloak analysis, and a path read reached the file and none of what it defines: "0 rules" for a
class-bound rule, the class's own knowledge listed as "not bound here" (`knowledge/note/
14b463e6257a4cb9bc4dfd1012eb0ac2`). Here the analysis's own store writes a small Java file's graph
through graph-service into Neo4j, then re-stores its L3 with every edge batch held back, while a
reader walks the file's contents the way the path roads do (`file_scope.CONTENT_EDGES`, the same
depth) as fast as it can.

* the reader never sees the file empty — it saw the old contents, then the new, never neither;
* the edge the new run no longer emits is gone afterwards (the sweep ran), the one it added is
  there, and another layer's edge is untouched — so "never empty" is not a store that deleted
  nothing.

Seen red on the store that swept before writing (the order this replaced): the reader's minimum
was 0 while the edges were held back.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY
from analysis_worker import edge_sweep, storage
from graph_service.domain.file_scope import CONTENT_DEPTH, CONTENT_EDGES
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "33333333-3333-3333-3333-333333333333"
FILE = f"{PID}::file/repo/src/Gzip.java"
MODULE = f"{PID}::java_file/repo/src/Gzip.java"
OTHER = f"{PID}::java_file/repo/src/Other.java"
CLASS = f"{PID}::java_class/org.acme.Gzip"
ENCODE = f"{PID}::java_function/org.acme.Gzip.encode"
FLUSH = f"{PID}::java_function/org.acme.Gzip.flush"
#: How long each edge batch of the re-store is held back — long enough that a reader polling every
#: 10 ms lands inside the window many times if there is one.
HELD_BACK_S = 0.5

# Built from the path roads' own constants, not from input — the driver's LiteralString demand
# guards against injection, which a module constant cannot carry.
CONTENTS_CYPHER = cast(
    "LiteralString",
    "MATCH (m)-[:MAPPED_TO]->(f:Entity {fqn: $file}) "
    f"MATCH (m)-[:{CONTENT_EDGES}*1..{CONTENT_DEPTH}]->(x) "
    "RETURN count(DISTINCT x) AS n",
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


def _node(fqn: str, label: str, name: str) -> NodeData:
    return NodeData(fqn=fqn, label=label, properties={"name": name})


def _edge(source: str, target: str, kind: str) -> EdgeData:
    return EdgeData(source_fqn=source, target_fqn=target, edge_type=kind, properties={})


L3_NODES = [_node(CLASS, "Class", "Gzip"), _node(ENCODE, "Function", "encode"), _node(FLUSH, "Function", "flush")]


async def _seed() -> None:
    """The file as a full analysis leaves it: L0 the file, L1 its module, L2 an import, L3 its class."""
    await storage._store_graph(PID, [_node(FILE, "File", "Gzip.java")], [], layer_key="L0_filesystem")
    await storage._store_graph(
        PID, [_node(MODULE, "JavaFile", "Gzip.java"), _node(OTHER, "JavaFile", "Other.java")],
        [_edge(MODULE, FILE, "MAPPED_TO")], layer_key="L1_structure",
    )
    await storage._store_graph(PID, [], [_edge(MODULE, OTHER, "IMPORTS")], layer_key="L2_dependencies")
    await storage._store_graph(
        PID, L3_NODES,
        [_edge(MODULE, CLASS, "DEFINES"), _edge(CLASS, ENCODE, "HAS_METHOD"), _edge(CLASS, FLUSH, "HAS_METHOD")],
        layer_key="L3_metrics",
    )


async def _read_while(driver: AsyncDriver, done: asyncio.Event) -> list[int]:
    seen: list[int] = []
    while not done.is_set():
        result = await driver.execute_query(CONTENTS_CYPHER, file=FILE)
        seen.append(int(result.records[0]["n"]))
        await asyncio.sleep(0.01)
    return seen


async def _count(driver: AsyncDriver, cypher: LiteralString, **params: Any) -> int:  # noqa: ANN401
    result = await driver.execute_query(cypher, **params)
    return int(result.records[0]["n"])


async def test_a_re_stored_layer_never_leaves_a_file_without_its_contents(
    neo4j_container: Neo4jContainer, driver: AsyncDriver, caplog: pytest.LogCaptureFixture,
) -> None:
    real_upsert = storage.upsert_rows

    async def held_back(stub: Any, *, nodes: Any = (), edges: Any = ()) -> Any:  # noqa: ANN401
        if edges:
            await asyncio.sleep(HELD_BACK_S)
        return await real_upsert(stub, nodes=nodes, edges=edges)

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ):
        await _seed()
        assert await _count(driver, CONTENTS_CYPHER, file=FILE) == 3, "the seed is the file as analysed"

        done = asyncio.Event()
        reader = asyncio.create_task(_read_while(driver, done))
        with patch.object(storage, "upsert_rows", held_back), caplog.at_level(
            logging.INFO, logger=edge_sweep.logger.name,
        ):
            # The next run: `flush` stops being a method of the class, `encode` starts calling it.
            await storage._store_graph(
                PID, L3_NODES,
                [_edge(MODULE, CLASS, "DEFINES"), _edge(CLASS, ENCODE, "HAS_METHOD"), _edge(ENCODE, FLUSH, "CALLS")],
                layer_key="L3_metrics",
            )
        done.set()
        seen = await reader

    assert len(seen) >= 10, f"the reader ran {len(seen)} times during the store — not a measurement"
    assert min(seen) > 0, (
        f"while the layer was re-stored the file read as EMPTY {seen.count(0)} of {len(seen)} "
        "times: the store deleted the layer's edges before writing its own"
    )
    assert await _count(driver, CONTENTS_CYPHER, file=FILE) == 2, "`flush` is no longer the class's"
    assert await _count(
        driver, "MATCH (:Entity {fqn: $c})-[r:HAS_METHOD]->(:Entity {fqn: $f}) RETURN count(r) AS n",
        c=CLASS, f=FLUSH,
    ) == 0, "the edge the run no longer emits was swept"
    # …and the sweep says so, with the count the real graph-service read back from Neo4j.
    [line] = [r.getMessage() for r in caplog.records if "no longer emits" in r.getMessage()]
    assert "Layer L3_metrics swept 1 edge it no longer emits" in line, line
    assert "HAS_METHOD 1" in line and "CALLS 0" in line, line
    assert await _count(
        driver, "MATCH (:Entity {fqn: $a})-[r:CALLS]->(:Entity {fqn: $b}) RETURN count(r) AS n",
        a=ENCODE, b=FLUSH,
    ) == 1
    assert await _count(
        driver, "MATCH (:Entity {fqn: $a})-[r:IMPORTS]->(:Entity {fqn: $b}) RETURN count(r) AS n",
        a=MODULE, b=OTHER,
    ) == 1, "another layer's edge is not the L3 store's to sweep"
    stamps = await driver.execute_query(
        cast(
            "LiteralString",
            "MATCH (a:Entity {project_id: $pid})-[r]->() WHERE type(r) IN $kinds "
            f"RETURN collect(DISTINCT r.{LAYER_STORE_PROPERTY}) AS stamps",
        ),
        pid=PID, kinds=["DEFINES", "HAS_METHOD", "CALLS"],
    )
    [stamp] = stamps.records[0]["stamps"]
    assert stamp, "every L3 edge carries the stamp of the store that wrote it last"
