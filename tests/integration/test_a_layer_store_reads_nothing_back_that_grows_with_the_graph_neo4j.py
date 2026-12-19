"""On a real graph-service and Neo4j: a layer store reads nothing back whose size grows with the graph.

Measured 2026-10-23 on the dev stand: analysis-worker-1 went 27.7 s without answering `/metrics`
(20:04:12Z) inside the store of keycloak's L3 — 100 617 nodes, 360 012 edges. ADR-216 had moved
computing out of the worker's event loop; storing stayed in it, and the store began by reading back
the fqn of EVERY node of each label it owns, to delete the ones the run did not emit again
(`_stored_fqns`). For keycloak's `Function` that is 80 040 rows in one 11.4 MB reply, which betterproto
decodes inside the loop: 7.5 s in the worker's image (2026-10-24), longer with three more layer
processes on the worker's two cores. The read itself planned as a scan of the `Function` fqn index of
every project on the stand — 3 743 425 rows, 7.5 million database accesses, about 42 s.

The store now stamps every node it writes (`LAYER_STORE_PROPERTY`, as it stamps its edges since
ADR-193) and, once the layer is written, has graph-service delete the layer's nodes without the stamp
and collapse twins: statements that answer with a count. What this pins:

* with ten times the largest label measured in one project left over from an earlier run, a store
  of a small layer never keeps the caller's loop from a turn for 0.5 s, no reply it receives carries
  more than one row, and every node the run did not write again is gone;
* a node the run writes again is the same node; another project's nodes, and a label the layer does
  not own, stay;
* a node of one of the layer's labels whose fqn the run writes under ANOTHER label is swept — the
  diff over fqns compared across labels could not see it;
* a store whose edges are refused deletes no node;
* the store names what it removed, per label, zero included.

## What this cannot do

The population is ten times one project's largest label, all of it stale. It does not measure the
live mix — a store that writes most of what it finds, on a graph of many projects — which was
measured on the stand instead (ADR-217).
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest, BatchUpsertResponse, QueryRequest, QueryResponse
from ai_council_shared.graph_batch import decode_rows
from ai_council_shared.graph_query import query_rows
from analysis_worker import node_sweep, storage
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess
from tests.loop_pause import worst_pause_while
from tests.scale_profile import HEADROOM, LARGEST_LABEL_IN_ONE_PROJECT

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "55555555-5555-5555-5555-555555555555"
OTHER = "66666666-6666-6666-6666-666666666666"
CLASS = f"{PID}::java_class/org.acme.Gzip"
ENCODE = f"{PID}::java_function/org.acme.Gzip.encode"
FLUSH = f"{PID}::java_function/org.acme.Gzip.flush"

#: The ADR-216 bound: how long the caller's loop may go without a turn while a layer is handled.
_LOOP_MAY_PAUSE_S = 0.5

_PLANT_STALE: LiteralString = (
    "UNWIND range(0, $n - 1) AS i "
    "CALL (i) { CREATE (:Entity:BaseEntity:Function {fqn: $pid + '::java_function/org.gone.F' + toString(i), "
    "project_id: $pid, written_by: 'analysis'}) } IN TRANSACTIONS OF 50000 ROWS"
)


def _layer() -> tuple[list[NodeData], list[EdgeData]]:
    nodes = [
        NodeData(fqn=CLASS, label="Class", properties={"name": "Gzip"}),
        NodeData(fqn=ENCODE, label="Function", properties={"name": "encode"}),
        NodeData(fqn=FLUSH, label="Function", properties={"name": "flush"}),
    ]
    edges = [
        EdgeData(source_fqn=CLASS, target_fqn=ENCODE, edge_type="HAS_METHOD", properties={}),
        EdgeData(source_fqn=CLASS, target_fqn=FLUSH, edge_type="HAS_METHOD", properties={}),
    ]
    return nodes, edges


class _Recorder:
    """graph-service's stub, recording how many rows each reply carried — or refusing edge batches."""

    def __init__(self, stub: Any, *, refuse_edges: bool) -> None:  # noqa: ANN401
        self._stub = stub
        self._refuse_edges = refuse_edges
        self.replies: list[tuple[str, int]] = []

    async def query(self, request: QueryRequest, **kwargs: Any) -> QueryResponse:  # noqa: ANN401
        reply = await self._stub.query(request, **kwargs)
        self.replies.append((" ".join(request.cypher.split()), len(query_rows(reply))))
        return reply

    async def batch_upsert(self, request: BatchUpsertRequest, **kwargs: Any) -> BatchUpsertResponse:  # noqa: ANN401
        if self._refuse_edges and decode_rows(request.rows)[1]:
            raise GRPCError(Status.INVALID_ARGUMENT, "an edge row is malformed")
        return await self._stub.batch_upsert(request, **kwargs)


async def _store(address: str, *, refuse_edges: bool = False) -> _Recorder:
    real = storage.create_stub
    recorders: list[_Recorder] = []

    def recording_stub(cls: Any, host: str, **kwargs: Any) -> tuple[_Recorder, Any]:  # noqa: ANN401
        stub, channel = real(cls, host, **kwargs)
        recorders.append(_Recorder(stub, refuse_edges=refuse_edges))
        return recorders[-1], channel

    nodes, edges = _layer()
    with patch.object(storage.settings, "graph_service_host", address), patch.object(
        storage, "create_stub", recording_stub,
    ):
        await storage._store_graph(PID, nodes, edges, layer_key="L3_metrics")
    [recorder] = recorders
    return recorder


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    await _clear(neo4j)
    try:
        yield neo4j
    finally:
        await _clear(neo4j)
        await neo4j.close()


async def _clear(neo4j: AsyncDriver) -> None:
    async with neo4j.session() as session:
        result = await session.run("MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 50000 ROWS")
        await result.consume()


async def _scalar(driver: AsyncDriver, cypher: LiteralString, **params: Any) -> Any:  # noqa: ANN401
    result = await driver.execute_query(cypher, **params)
    return result.records[0][0]


@pytest.mark.usefixtures("frozen_history")
async def test_a_store_over_ten_times_the_largest_label_reads_nothing_back(
    neo4j_container: Neo4jContainer, driver: AsyncDriver,
) -> None:
    stale = HEADROOM * LARGEST_LABEL_IN_ONE_PROJECT
    async with driver.session() as session:
        planted = await session.run(_PLANT_STALE, n=stale, pid=PID)
        await planted.consume()
    assert await _scalar(
        driver, "MATCH (n:Function {project_id: $pid}) RETURN count(n)", pid=PID,
    ) == stale, "the graph as an earlier run left it"

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph:
        recorder: list[_Recorder] = []

        async def store() -> None:
            recorder.append(await _store(graph.address))

        pause = await worst_pause_while(store)

    widest = max(recorder[0].replies, key=lambda reply: reply[1])
    assert pause < _LOOP_MAY_PAUSE_S, (
        f"the store kept its caller's loop from a turn for {pause:.2f}s; its widest reply was "
        f"{widest[1]} rows: {widest[0]}"
    )
    assert widest[1] <= 1, (
        f"the store read back {widest[1]} rows in one reply, and decoded them in the caller's loop: {widest[0]}"
    )
    assert await _scalar(
        driver, "MATCH (n:Function {project_id: $pid}) RETURN collect(n.fqn)", pid=PID,
    ) in ([ENCODE, FLUSH], [FLUSH, ENCODE]), "every node the run did not write again is gone, and only those"


_PLANT_NEIGHBOURS: LiteralString = (
    "CREATE (:Entity:BaseEntity:Function {fqn: $encode, project_id: $pid, name: 'encode', written_by: 'analysis'}) "
    "CREATE (:Entity:BaseEntity:Function {fqn: $gone, project_id: $pid, written_by: 'analysis'}) "
    "CREATE (:Entity:BaseEntity:Class {fqn: $gone_class, project_id: $pid, written_by: 'analysis'}) "
    # The same entity under the label it had before: the run writes `CLASS` as a Class.
    "CREATE (:Entity:BaseEntity:Function {fqn: $cls, project_id: $pid, written_by: 'analysis'}) "
    "CREATE (:Entity:BaseEntity:Function {fqn: $other_fn, project_id: $other, written_by: 'analysis'}) "
    "CREATE (:Entity:BaseEntity:File {fqn: $file, project_id: $pid, path: 'Gzip.java', written_by: 'analysis'})"
)


async def _plant_neighbours(driver: AsyncDriver) -> str:
    await driver.execute_query(
        _PLANT_NEIGHBOURS, pid=PID, other=OTHER, encode=ENCODE, cls=CLASS,
        gone=f"{PID}::java_function/org.acme.Gzip.legacy", gone_class=f"{PID}::java_class/org.acme.Old",
        other_fn=f"{OTHER}::java_function/org.acme.Gzip.legacy", file=f"{PID}::file/Gzip.java",
    )
    return await _scalar(driver, "MATCH (n:Function {fqn: $fqn}) RETURN elementId(n)", fqn=ENCODE)


async def test_the_store_removes_exactly_what_the_run_did_not_write_again(
    neo4j_container: Neo4jContainer, driver: AsyncDriver, caplog: pytest.LogCaptureFixture,
) -> None:
    encode_id = await _plant_neighbours(driver)

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, caplog.at_level(
        logging.INFO, logger=node_sweep.logger.name,
    ):
        await _store(graph.address)

    result = await driver.execute_query(
        "MATCH (n:Entity) WHERE n.project_id = $pid RETURN n.fqn AS fqn, labels(n) AS labels", pid=PID,
    )
    left = sorted(
        (label, record["fqn"]) for record in result.records for label in record["labels"]
        if label in {"Class", "Function", "Endpoint", "File"}
    )
    assert left == sorted([
        ("Class", CLASS), ("Function", ENCODE), ("Function", FLUSH), ("File", f"{PID}::file/Gzip.java"),
    ]), "the stale Function and Class are gone, the old-label node of a live entity too; the File is not L3's"
    assert await _scalar(
        driver, "MATCH (n:Function {fqn: $fqn}) RETURN elementId(n)", fqn=ENCODE,
    ) == encode_id, "a node the run writes again is the same node"
    assert await _scalar(
        driver, "MATCH (n:Function {project_id: $other}) RETURN count(n)", other=OTHER,
    ) == 1, "another project's nodes are not this store's"
    [line] = [r.getMessage() for r in caplog.records if "it did not write again" in r.getMessage()]
    expected = r"Layer L3_metrics removed 3 nodes it did not write again .*Class 1, Function 2, Endpoint 0"
    assert re.search(expected, line), line


async def test_a_store_whose_edges_are_refused_deletes_no_node(
    neo4j_container: Neo4jContainer, driver: AsyncDriver,
) -> None:
    await _plant_neighbours(driver)
    before = await _scalar(driver, "MATCH (n:Entity {project_id: $pid}) RETURN count(n)", pid=PID)

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, pytest.raises(GRPCError):
        await _store(graph.address, refuse_edges=True)

    assert await _scalar(
        driver, "MATCH (n:Entity {project_id: $pid}) WHERE n.fqn ENDS WITH '.legacy' RETURN count(n)", pid=PID,
    ) == 1, "the previous run's node was deleted although this run could not write its layer"
    assert await _scalar(
        driver, "MATCH (n:Entity {project_id: $pid}) RETURN count(n)", pid=PID,
    ) == before + 2, "the nodes were written (FLUSH and the Class are new), and nothing was taken away"
