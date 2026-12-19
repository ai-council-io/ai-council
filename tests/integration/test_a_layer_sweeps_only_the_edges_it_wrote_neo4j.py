"""On a real Neo4j: a layer store sweeps the edges IT wrote, even where another layer writes the same kind.

The sweep after a full layer store (ADR-193) used to key on (edge type, source label) alone. Where two
layers write one kind from one label — `CONTAINS` from `Directory` (L0 and L1), `CONTAINS` from
`CppNamespace` (L1 and L3) — one layer's sweep either deleted the other's edges (the label was in its
list) or nobody swept them (it was not), so a re-analysis kept edges the code no longer has
(`knowledge/note/6078686bd74f48739a9b3208947194a8`). The stamp now names the layer that wrote the edge,
and a layer sweeps only edges stamped by itself, or stamped by no layer at all.

Two runs in pipeline order through the analysis's own store and a real graph-service; between the
layers of the second run the graph is read the way a reader would see it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY
from analysis_worker import storage
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "44444444-4444-4444-4444-444444444444"
SRC = f"{PID}::dir/repo/src"
LIB = f"{PID}::dir/repo/lib"
MAIN_C = f"{PID}::file/repo/src/main.c"
UTIL_C = f"{PID}::file/repo/src/util.c"
GEN_C = f"{PID}::file/repo/src/gen.c"
NAMESPACE = f"{PID}::cpp_namespace/acme"
GZIP = f"{PID}::cpp_class/acme::Gzip"
ZIP = f"{PID}::cpp_class/acme::Zip"
CORE = f"{PID}::arch_group/core"
PACKAGE = f"{PID}::python_package/acme.web"
DOMAIN = f"{PID}::python_package/acme.domain"
#: An edge a store before this change wrote: its stamp names no layer.
LEGACY = f"{PID}::file/repo/src/legacy.c"


def _node(fqn: str, label: str) -> NodeData:
    return NodeData(fqn=fqn, label=label, properties={"name": fqn.rsplit("/", 1)[-1]})


def _edge(source: str, target: str, kind: str) -> EdgeData:
    return EdgeData(source_fqn=source, target_fqn=target, edge_type=kind, properties={})


L0_NODES = [_node(SRC, "Directory"), _node(LIB, "Directory"), _node(MAIN_C, "File"), _node(UTIL_C, "File"),
            _node(GEN_C, "File"), _node(LEGACY, "File")]
L1_NODES = [_node(NAMESPACE, "CppNamespace"), _node(PACKAGE, "PythonPackage"), _node(DOMAIN, "PythonPackage")]
L3_NODES = [_node(GZIP, "Class"), _node(ZIP, "Class")]
L4_NODES = [_node(CORE, "ArchGroup")]


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    neo4j = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    await neo4j.execute_query("MATCH (n) DETACH DELETE n")
    try:
        yield neo4j
    finally:
        await neo4j.execute_query("MATCH (n) DETACH DELETE n")
        await neo4j.close()


async def _has(driver: AsyncDriver, source: str, kind: str, target: str) -> bool:
    cypher = cast(
        "LiteralString", f"MATCH (:Entity {{fqn: $a}})-[r:{kind}]->(:Entity {{fqn: $b}}) RETURN count(r) AS n",
    )
    result = await driver.execute_query(cypher, a=source, b=target)
    return int(result.records[0]["n"]) > 0


async def _first_run(driver: AsyncDriver) -> None:
    await storage._store_graph(
        PID, L0_NODES,
        [_edge(SRC, MAIN_C, "CONTAINS"), _edge(SRC, UTIL_C, "CONTAINS"), _edge(SRC, LEGACY, "CONTAINS")],
        layer_key="L0_filesystem",
    )
    # L1 restates one of L0's edges (a C package is its directory) and writes one L0 does not.
    await storage._store_graph(
        PID, L1_NODES, [_edge(SRC, MAIN_C, "CONTAINS"), _edge(SRC, GEN_C, "CONTAINS")], layer_key="L1_structure",
    )
    await storage._store_graph(PID, [], [_edge(SRC, LIB, "DEPENDS_ON")], layer_key="L2_dependencies")
    await storage._store_graph(
        PID, L3_NODES, [_edge(NAMESPACE, GZIP, "CONTAINS"), _edge(NAMESPACE, ZIP, "CONTAINS")], layer_key="L3_metrics",
    )
    await storage._store_graph(
        PID, L4_NODES, [_edge(SRC, CORE, "BELONGS_TO"), _edge(PACKAGE, DOMAIN, "VIOLATES_DEPENDENCY")],
        layer_key="L4_architecture",
    )
    # What a store before the writer was named left behind: a stamp that names no layer.
    await driver.execute_query(
        cast("LiteralString", f"MATCH (:Entity {{fqn: $a}})-[r:CONTAINS]->(:Entity {{fqn: $b}}) "
                              f"SET r.{LAYER_STORE_PROPERTY} = 'b8853b8959a24a9a8c9fff94cb14ef09'"),
        a=SRC, b=LEGACY,
    )


async def test_each_layer_sweeps_its_own_edges_and_leaves_another_layer_s(
    neo4j_container: Neo4jContainer, driver: AsyncDriver,
) -> None:
    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ):
        await _first_run(driver)
        assert await _has(driver, SRC, "CONTAINS", GEN_C) and await _has(driver, NAMESPACE, "CONTAINS", ZIP), (
            "the first run is the graph as analysed"
        )

        # The second run: the code moved. L0 no longer has legacy.c; nothing else changed for L0 and L1.
        await storage._store_graph(
            PID, L0_NODES, [_edge(SRC, MAIN_C, "CONTAINS"), _edge(SRC, UTIL_C, "CONTAINS")],
            layer_key="L0_filesystem",
        )
        after_l0: dict[str, Any] = {
            "L1's own edge": await _has(driver, SRC, "CONTAINS", GEN_C),
            "the edge both write": await _has(driver, SRC, "CONTAINS", MAIN_C),
            "the edge no layer emits": await _has(driver, SRC, "CONTAINS", LEGACY),
        }
        await storage._store_graph(
            PID, L1_NODES, [_edge(SRC, MAIN_C, "CONTAINS"), _edge(SRC, GEN_C, "CONTAINS")], layer_key="L1_structure",
        )
        after_l1 = {"L3's namespace edge": await _has(driver, NAMESPACE, "CONTAINS", GZIP)}
        # L2: the dependency between the directories turned around. L3: Zip left the namespace.
        await storage._store_graph(PID, [], [_edge(LIB, SRC, "DEPENDS_ON")], layer_key="L2_dependencies")
        await storage._store_graph(PID, L3_NODES, [_edge(NAMESPACE, GZIP, "CONTAINS")], layer_key="L3_metrics")
        # L4: src left the core group, the web package stopped violating the domain.
        await storage._store_graph(PID, L4_NODES, [], layer_key="L4_architecture")

    assert after_l0["L1's own edge"], "L0's sweep took an edge only L1 writes, before L1 wrote it again"
    assert after_l0["the edge both write"]
    assert not after_l0["the edge no layer emits"], "an edge whose stamp names no layer is swept by its owner"
    assert after_l1["L3's namespace edge"], "L1's sweep took L3's edge from a namespace, before L3 wrote it again"
    assert await _has(driver, NAMESPACE, "CONTAINS", GZIP)
    assert not await _has(driver, NAMESPACE, "CONTAINS", ZIP), "L3 swept the namespace edge it no longer emits"
    assert not await _has(driver, SRC, "DEPENDS_ON", LIB), "L2 swept the directory dependency it no longer emits"
    assert not await _has(driver, SRC, "BELONGS_TO", CORE), "L4 swept the directory membership it no longer emits"
    assert not await _has(driver, PACKAGE, "VIOLATES_DEPENDENCY", DOMAIN), (
        "L4 swept the package violation it no longer emits"
    )
    assert await _has(driver, SRC, "CONTAINS", GEN_C) and await _has(driver, SRC, "CONTAINS", UTIL_C)


@pytest.mark.parametrize("rerun", ["full", "error", "incremental"])
async def test_empty_layer_reconciles_only_a_successful_full_result(
    neo4j_container: Neo4jContainer, driver: AsyncDriver, rerun: str,
) -> None:
    layer = "L4_architecture"
    initial = AnalysisResult(
        layer=layer, language=Language.PYTHON, nodes=L4_NODES,
        edges=[_edge(PACKAGE, DOMAIN, "VIOLATES_DEPENDENCY")],
    )
    empty = AnalysisResult(
        layer=layer, language=Language.PYTHON,
        errors=["L1_structure and L2_dependencies results required"] if rerun == "error" else [],
    )
    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ):
        await storage.store_layer_results(
            PID, "L1_structure", AnalysisResult(layer="L1_structure", language=Language.PYTHON, nodes=L1_NODES),
        )
        await storage.store_layer_results(PID, layer, initial, job_id="first")
        assert await _has(driver, PACKAGE, "VIOLATES_DEPENDENCY", DOMAIN)
        assert layer in await storage.get_completed_layers(PID, job_id="first")

        await storage.store_layer_results(
            PID, layer, empty, job_id="second",
            incremental_cleanup_fqns={PACKAGE} if rerun == "incremental" else None,
        )
        completed = await storage.get_completed_layers(PID, job_id="second")
        if rerun == "error":
            assert layer in await storage.get_completed_layers(PID, job_id="first")

    nodes = await driver.execute_query(
        "MATCH (n:Entity) WHERE n.fqn IN $fqns RETURN collect(n.fqn) AS fqns",
        fqns=[CORE, PACKAGE, DOMAIN],
    )
    assert set(nodes.records[0]["fqns"]) == ({PACKAGE, DOMAIN} if rerun == "full" else {CORE, PACKAGE, DOMAIN})
    assert await _has(driver, PACKAGE, "VIOLATES_DEPENDENCY", DOMAIN) == (rerun != "full")
    assert (layer in completed) == (rerun != "error")
