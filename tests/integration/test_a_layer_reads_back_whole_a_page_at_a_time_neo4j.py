"""On a real graph-service and Neo4j: a layer is read back whole, a bounded page at a time (ADR-220).

`load_layer_result` reads a stored layer back — for a run that resumes or runs a layer alone, and the
full L8 after an incremental store. It read each half in ONE reply: keycloak's L3 came back as 118 MB of
nodes and 172 MB of edges, the worker's loop stood 8.6 s building them, and the read took 171 s
(2026-10-24). It now reads pages in fqn order through `Entity(project_id, fqn)`.

What this pins, against the single statement the read replaced (`_WHOLE_NODES` / `_WHOLE_EDGES`, kept
here as the specification of "the layer"):

* every node and edge of the layer arrives exactly once — across page boundaries, with two nodes
  sharing an fqn on a boundary and a source whose edges cross one;
* nothing outside it arrives: another project, a label the layer does not own, an edge type it does
  not own, a governed far end;
* no reply carries more than a page and the rest of its last key;
* no page statement sorts — the layer's two, the vector pass's two and a source's old findings, which
  page the same way: their plans take the order from the index they pin. A sort is a pass over the
  rest of the project on EVERY page — 258 ms a page of keycloak when it did (2026-10-24) — and on this
  store's statistics the planner chose one until the index was pinned;
* the vector pass reads every node under the label the pass a label at a time read it under.

## What this cannot do

The plans are the plans of this store's statistics; the stand's planner was checked on keycloak itself
(ADR-220). The volume is three pages, not ten times a project: that is
`tests/unit/test_analysis_worker/test_a_layer_read_at_ten_times_the_largest_never_holds_the_loop.py`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from types import ModuleType
from typing import TYPE_CHECKING, Any, LiteralString
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from ai_council_shared.graph_labels import governed_exclusion
from ai_council_shared.graph_query import query_rows
from analysis_worker import external_findings, storage
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.graph_service_process import GraphServiceProcess

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

PID = "77777777-7777-7777-7777-777777777777"
OTHER = "88888888-8888-8888-8888-888888888888"
PAGE = storage._LAYER_PAGE_ROWS
LABELS = ["Class", "Function"]
TYPES = ["HAS_METHOD", "CALLS"]
#: Functions, so that the layer is three pages. The holder Class sorts first (`java_class/` before
#: `java_function/`), so Function `PAGE - 2` is the last row of the first page: it has a twin Class of
#: its fqn, and its CALLS — one in the chain and `HUB_CALLS` more — start on that page's last row.
FUNCTIONS = 2 * PAGE + 300
TWIN_AT = PAGE - 2
HUB_AT = PAGE - 2
HUB_CALLS = 40

# The read before ADR-220, word for word: one statement per half. What it answered is what the paged
# read must answer.
_WHOLE_NODES = f"""
    MATCH (n:Entity {{project_id: $pid}})
    WHERE {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    RETURN n.fqn AS fqn,
           head([lbl IN labels(n) WHERE lbl IN $labels]) AS label,
           properties(n) AS props
"""
_WHOLE_EDGES = f"""
    MATCH (s:Entity {{project_id: $pid}})-[r]->(t)
    WHERE {governed_exclusion('s')}
      AND {governed_exclusion('t')}
      AND type(r) IN $types
    RETURN s.fqn AS source_fqn, t.fqn AS target_fqn,
           type(r) AS edge_type, properties(r) AS props
"""

_PLANT: LiteralString = """
    UNWIND range(0, $functions - 1) AS i
    CREATE (:Entity:BaseEntity:Function {
        fqn: $pid + '::java_function/org.acme.F' + right('00000' + toString(i), 5),
        project_id: $pid, name: 'f' + toString(i), loc: toString(i % 97), written_by: 'analysis'})
    WITH count(*) AS planted
    MATCH (f:Function {project_id: $pid})
    WITH f ORDER BY f.fqn
    WITH collect(f) AS functions
    UNWIND range(0, size(functions) - 2) AS i
    WITH functions, i, functions[i] AS caller, functions[i + 1] AS callee
    CREATE (caller)-[:CALLS {line: toString(i)}]->(callee)
    WITH DISTINCT functions
    UNWIND range(1, $hub_calls) AS j
    WITH functions[$hub_at] AS hub, functions[($hub_at + 1 + j) % size(functions)] AS callee, j
    CREATE (hub)-[:CALLS {line: 'hub' + toString(j)}]->(callee)
"""

_PLANT_NEIGHBOURS: LiteralString = """
    MATCH (twin_of:Function {project_id: $pid})
    WITH twin_of ORDER BY twin_of.fqn SKIP $twin_at LIMIT 1
    CREATE (:Entity:BaseEntity:Class {fqn: twin_of.fqn, project_id: $pid, name: 'twin', written_by: 'analysis'})
    WITH twin_of
    CREATE (c:Entity:BaseEntity:Class {fqn: $pid + '::java_class/org.acme.Holder', project_id: $pid})
    CREATE (c)-[:HAS_METHOD]->(twin_of)
    CREATE (c)-[:DEPENDS_ON]->(twin_of)
    CREATE (:Entity:BaseEntity:Directory {fqn: $pid + '::java_function/org.acme.F00010~dir', project_id: $pid})
    CREATE (:Entity:BaseEntity:Function {fqn: $other + '::java_function/org.acme.F00001', project_id: $other})
    CREATE (:Entity:BaseEntity:Function {project_id: $pid, name: 'no fqn'})
    CREATE (k:Entity:BaseEntity:KnowledgeEntry {fqn: $pid + '::knowledge/note/k', project_id: $pid})
    CREATE (twin_of)-[:CALLS]->(k)
"""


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


async def _plant(driver: AsyncDriver) -> None:
    await driver.execute_query(_PLANT, pid=PID, functions=FUNCTIONS, hub_at=HUB_AT, hub_calls=HUB_CALLS)
    await driver.execute_query(_PLANT_NEIGHBOURS, pid=PID, other=OTHER, twin_at=TWIN_AT)


async def _whole(driver: AsyncDriver) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """The layer as the single statements answered it — a node without an fqn left out (see `_plant`)."""
    nodes = await driver.execute_query(_WHOLE_NODES, pid=PID, labels=LABELS)  # type: ignore[arg-type]
    edges = await driver.execute_query(_WHOLE_EDGES, pid=PID, types=TYPES)  # type: ignore[arg-type]
    return (
        sorted((r["fqn"], r["label"], r["props"].get("name")) for r in nodes.records if r["fqn"] is not None),
        sorted((r["source_fqn"], r["target_fqn"], r["edge_type"], str(r["props"].get("line"))) for r in edges.records),
    )


class _Recorder:
    """graph-service's stub, recording how many rows each layer page carried."""

    def __init__(self, stub: Any, pages: list[tuple[str, int]]) -> None:  # noqa: ANN401
        self._stub = stub
        self._pages = pages

    async def query(self, request: QueryRequest, **kwargs: Any) -> QueryResponse:  # noqa: ANN401
        reply = await self._stub.query(request, **kwargs)
        half = {storage._LOAD_NODES_CYPHER: "nodes", storage._LOAD_EDGES_CYPHER: "edges"}.get(request.cypher)
        if half:
            self._pages.append((half, len(query_rows(reply))))
        return reply


async def test_a_layer_reads_back_what_the_single_statements_did_a_bounded_page_at_a_time(
    neo4j_container: Neo4jContainer, driver: AsyncDriver,
) -> None:
    await _plant(driver)
    whole_nodes, whole_edges = await _whole(driver)
    assert len(whole_nodes) == FUNCTIONS + 2, "the layer: every Function, the twin Class and the holder Class"
    assert len(whole_edges) == FUNCTIONS - 1 + HUB_CALLS + 1, "the chain, the hub's calls, the holder's method"

    pages: list[tuple[str, int]] = []
    real = storage.create_stub

    def recording_stub(cls: Any, host: str, **kwargs: Any) -> tuple[_Recorder, Any]:  # noqa: ANN401
        stub, channel = real(cls, host, **kwargs)
        return _Recorder(stub, pages), channel

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ), patch.object(storage, "create_stub", recording_stub):
        nodes = await storage._load_nodes(PID, LABELS)
        edges = await storage._load_edges(PID, TYPES)

    assert sorted((n.fqn, n.label, n.properties.get("name")) for n in nodes) == whole_nodes, (
        "the paged read answers every node of the layer the single statement answered, each once"
    )
    assert sorted((e.source_fqn, e.target_fqn, e.edge_type, str(e.properties.get("line"))) for e in edges) == (
        whole_edges
    ), "the paged read answers every edge of the layer the single statement answered, each once"
    node_pages = [rows for half, rows in pages if half == "nodes"]
    edge_pages = [rows for half, rows in pages if half == "edges"]
    assert node_pages[0] == PAGE + 1, f"node pages {node_pages}: the twin rides with its key's page"
    assert max(edge_pages) <= PAGE + HUB_CALLS, f"edge pages {edge_pages}: one page grew past its last key"
    assert edge_pages[0] > PAGE, f"edge pages {edge_pages}: the hub's calls came in the page that holds it"


@pytest.mark.parametrize(
    ("module", "cypher"),
    [
        (storage, "_LOAD_NODES_CYPHER"),
        (storage, "_LOAD_EDGES_CYPHER"),
        (storage, "_VECTORIZE_PAGE_CYPHER"),
        (storage, "_VECTORIZE_SCOPED_PAGE_CYPHER"),
        (external_findings, "_OLD_FINDING_FQNS_CYPHER"),
    ],
)
async def test_a_page_takes_its_order_from_the_index_and_sorts_nothing(
    driver: AsyncDriver, module: ModuleType, cypher: str,
) -> None:
    await _plant(driver)
    plan = await driver.execute_query(
        "EXPLAIN " + getattr(module, cypher),
        pid=PID, after="", labels=LABELS, types=TYPES, fqns=[f"{PID}::java_class/org.acme.Holder"],
        source="sonarqube", unit="", known_units="",
    )
    operators = _operators(plan.summary.plan)
    sorts = [op for op in operators if op.split("@")[0] in {"Sort", "Top", "PartialSort", "PartialTop"}]
    assert not sorts, f"{cypher} sorts the rest of the project on every page: {operators}"
    assert any(op.startswith("NodeIndexSeek") for op in operators), f"{cypher} seeks no index: {operators}"


def _operators(plan: dict[str, Any] | None) -> list[str]:
    """The plan's operators, depth first — the driver hands an EXPLAIN's plan back as a dict."""
    if not plan:
        return []
    return [str(plan["operatorType"]), *(op for child in plan.get("children", []) for op in _operators(child))]


async def _per_label(driver: AsyncDriver) -> list[tuple[str, str]]:
    """The vector pass's nodes as it read them before ADR-220: a label at a time in sorted order, an fqn
    kept under the first label it was met with."""
    seen: dict[str, str] = {}
    for label in sorted(storage.GRAPH_VECTORIZED_LABELS):
        result = await driver.execute_query(
            f"MATCH (n:{label} {{project_id: $pid}}) WHERE n.fqn IS NOT NULL RETURN n.fqn AS fqn",  # type: ignore[arg-type]
            pid=PID,
        )
        for record in result.records:
            seen.setdefault(record["fqn"], label)
    return sorted(seen.items())


async def test_the_vector_pass_reads_every_node_under_the_label_it_read_it_under_before(
    neo4j_container: Neo4jContainer, driver: AsyncDriver,
) -> None:
    """The label is part of a point's id (`analysis_point_id`): a node read under another label than
    before is a new point, and the stored one is deleted — the whole project embedded again."""
    await _plant(driver)
    both = f"{PID}::java_class/org.acme.Both"
    await driver.execute_query(
        "CREATE (:Entity:BaseEntity:Function:Class {fqn: $fqn, project_id: $pid, name: 'both'})", fqn=both, pid=PID,
    )
    expected = await _per_label(driver)

    with GraphServiceProcess(neo4j_url=neo4j_container.get_connection_url()) as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ):
        read = sorted([
            (node.fqn, node.label)
            async for page in storage._vectorize_pages(PID, None)
            for node in storage._page_nodes(page)
        ])
        scoped = [
            (node.fqn, node.label)
            async for page in storage._vectorize_pages(PID, json.dumps([both]))
            for node in storage._page_nodes(page)
        ]

    assert len(expected) > storage._VECTORIZE_PAGE_SIZE, "more than one page of the pass"
    assert read == expected, "the pass reads every node it read before, each under the same label"
    assert scoped == [(both, "Class")], "a scoped pass reads the node it names, under the same label"
