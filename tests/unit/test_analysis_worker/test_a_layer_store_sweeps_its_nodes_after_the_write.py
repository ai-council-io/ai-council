"""A layer store reconciles its nodes after the write, on the server, and reads nothing back to do it.

Measured 2026-10-23/24 on the dev stand: to delete the nodes a run did not emit again, the store read
back the fqn of every node of each label the layer owns (`_stored_fqns`) and diffed them in the worker.
For keycloak's `Function` that was 80 040 rows in one 11.4 MB reply, decoded by betterproto inside
the worker's event loop — 7.5 s in its image — and a 27.7 s `/metrics` gap during the L3 store when
three more layer processes shared the worker's two cores. The store stamps owned nodes and asks
graph-service to delete the layer's nodes without a live stamp and to collapse twins — statements that
answer with a count. What these tests pin, against a double of graph-service that records every call
in order (the deletions themselves are held on a real Neo4j by
`tests/integration/test_a_layer_store_reads_nothing_back_that_grows_with_the_graph_neo4j.py`):

* a full store sends no read at all — every reply it decodes is a count;
* the sweep preserves every stamp carried by an owned node or edge;
* each label the layer owns is swept, after the last batch and before the layer's edges are swept;
* a store whose edges could not be written sweeps no node, an incremental store sweeps none;
* the sweep says what it removed per label in one line, zero included, a count it could not read
  is unknown, and a sweep that removes a whole statement's worth asks again;
* twins of the entities the run wrote are collapsed after the sweep, and said when there were any;
* no vector is touched: `_store_vectors` reconciles vectors by content hash.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_proto.ai_council.graph.v1 import BatchUpsertResponse, QueryResponse
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY, decode_rows
from analysis_worker import node_sweep, storage
from grpclib.const import Status
from grpclib.exceptions import GRPCError

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"


def _labels_of(request: Any) -> list[str]:  # noqa: ANN401
    """The labels a node statement covers — sent as a parameter, one statement for the layer."""
    return json.loads(request.parameters["labels"])


def _is_node_sweep(cypher: str) -> bool:
    return bool(re.search(r"DETACH DELETE n\b", cypher)) and LAYER_STORE_PROPERTY in cypher


def _is_twin_collapse(cypher: str) -> bool:
    return "DETACH DELETE twin" in cypher


def _deletes_a_layer_node(cypher: str) -> bool:
    """Any statement that deletes a node other than the layer's metadata, whatever its shape."""
    return "DETACH DELETE" in cypher and "LayerMetadata" not in cypher


def _row(column: str, value: object) -> QueryResponse:
    """One row of one column, as graph-service sends it."""
    return query_reply({column: value})


class _Graph:
    """graph-service as a layer store meets it: every query and every batch, in the order sent.

    ``sweeps`` answers the node sweep statements in turn — per label, what the statement removed,
    ``None`` for a reply with no row — and then nothing removed; ``twins`` answers the twin collapse
    per label with (entities, nodes removed, examples). Labels that removed nothing are left out of a
    reply, as Cypher's `collect` leaves them out.
    """

    def __init__(
        self, *, refuse_edges: bool = False,
        sweeps: list[dict[str, int] | None] | None = None,
        twins: dict[str, tuple[int, int, list[str]]] | None = None,
    ) -> None:
        self.refuse_edges = refuse_edges
        self.sweeps = list(sweeps or [])
        self.twins = twins or {}
        self.events: list[tuple[str, Any]] = []

    async def query(self, request: Any, **_kw: Any) -> QueryResponse:  # noqa: ANN401
        self.events.append(("query", request))
        if _is_node_sweep(request.cypher):
            removed = self.sweeps.pop(0) if self.sweeps else {}
            if removed is None:
                return query_reply()
            return _row("removed", [[label, n] for label, n in removed.items() if n])
        if _is_twin_collapse(request.cypher):
            twins, self.twins = self.twins, {}
            return _row("twins", [[label, *answer] for label, answer in twins.items()])
        if "DELETE r" in request.cypher:
            return _row("swept", 0)
        return query_reply()

    async def batch_upsert(self, request: Any, **_kw: Any) -> BatchUpsertResponse:  # noqa: ANN401
        nodes, edges = decode_rows(request.rows)
        if edges and self.refuse_edges:
            raise GRPCError(Status.INVALID_ARGUMENT, "an edge row is malformed")
        self.events.append(("batch", (nodes, edges)))
        return BatchUpsertResponse(upserted_nodes=len(nodes), created_edges=len(edges))

    def queries(self, which: Any) -> list[tuple[int, Any]]:  # noqa: ANN401
        return [(i, r) for i, (kind, r) in enumerate(self.events) if kind == "query" and which(r.cypher)]

    def batches(self) -> list[tuple[int, Any]]:
        return [(i, rows) for i, (kind, rows) in enumerate(self.events) if kind == "batch"]


def _layer() -> tuple[list[NodeData], list[EdgeData]]:
    cls = f"{PID}::java_class/org.acme.Gzip"
    method = f"{PID}::java_function/org.acme.Gzip.encode"
    nodes = [
        NodeData(fqn=cls, label="Class", properties={"name": "Gzip"}),
        NodeData(fqn=method, label="Function", properties={"name": "encode"}),
    ]
    return nodes, [EdgeData(source_fqn=cls, target_fqn=method, edge_type="HAS_METHOD", properties={})]


async def _store(
    monkeypatch: pytest.MonkeyPatch, graph: _Graph, layer_key: str = "L3_metrics", **kwargs: Any,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    monkeypatch.setattr(storage, "create_stub", lambda *_a, **_k: (graph, MagicMock()))
    monkeypatch.setattr(storage, "close_channel_safely", AsyncMock())
    nodes, edges = _layer()
    return await storage._store_graph(PID, nodes, edges, layer_key=layer_key, **kwargs)


def _removal_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "it did not write again" in r.getMessage()]


@pytest.mark.asyncio
async def test_a_full_store_sends_no_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read's reply is decoded in the caller's loop, and what a store could read back is the
    layer's whole population: the read it used to send was 80 040 rows for one label of keycloak."""
    graph = _Graph()

    await _store(monkeypatch, graph)

    reads = [r.cypher for _, r in graph.queries(lambda _c: True) if not r.write]
    assert reads == [], f"a layer store read the graph back: {reads}"


@pytest.mark.asyncio
async def test_the_sweep_keeps_every_current_node_and_edge_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = _Graph()

    await _store(monkeypatch, graph)

    rows = [rows for _, rows in graph.batches()]
    node_stamps = {node.properties.get(LAYER_STORE_PROPERTY) for nodes, _ in rows for node in nodes}
    edge_stamps = {edge.properties.get(LAYER_STORE_PROPERTY) for _, edges in rows for edge in edges}
    assert node_stamps and edge_stamps
    expected = node_stamps | edge_stamps
    assert all(stamp and stamp.startswith("L3_metrics:") for stamp in expected)
    for _, request in graph.queries(lambda c: _is_node_sweep(c) or "DELETE r" in c):
        assert set(json.loads(request.parameters["live_stamps"])) == expected


@pytest.mark.parametrize("layer_key", sorted(storage.LAYER_CLEANUP_LABELS))
@pytest.mark.asyncio
async def test_each_label_the_layer_owns_is_swept_after_the_write(
    monkeypatch: pytest.MonkeyPatch, layer_key: str,
) -> None:
    graph = _Graph()

    await _store(monkeypatch, graph, layer_key)

    sweeps = graph.queries(_is_node_sweep)
    assert [_labels_of(r) for _, r in sweeps] == [storage.LAYER_CLEANUP_LABELS[layer_key]], (
        "one statement for every label the layer owns"
    )
    last_batch = max(i for i, _ in graph.batches())
    assert all(i > last_batch for i, _ in sweeps), "a node was deleted before the layer was written"
    live = json.loads(sweeps[0][1].parameters["live_stamps"])
    for _, (nodes, _) in graph.batches():
        for node in nodes:
            if node.label in storage.LAYER_CLEANUP_LABELS[layer_key]:
                assert node.properties[LAYER_STORE_PROPERTY] in live
            else:
                assert LAYER_STORE_PROPERTY not in node.properties
    edge_sweeps = graph.queries(lambda c: "DELETE r" in c)
    assert all(i > max(j for j, _ in sweeps) for i, _ in edge_sweeps), (
        "the layer's edges are swept after its nodes, among the nodes that stay"
    )


@pytest.mark.asyncio
async def test_a_layer_that_owns_no_label_sweeps_no_node_and_clears_its_metadata_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()

    await _store(monkeypatch, graph, "L2_dependencies")

    assert graph.queries(_is_node_sweep) == []
    [(at, _meta)] = graph.queries(lambda c: "LayerMetadata" in c)
    assert at < min(i for i, _ in graph.batches()), "the previous run's metadata goes before the write"


@pytest.mark.asyncio
async def test_a_store_whose_edges_could_not_be_written_sweeps_no_node(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = _Graph(refuse_edges=True)

    with pytest.raises(GRPCError):
        await _store(monkeypatch, graph)

    assert graph.queries(_deletes_a_layer_node) == [], (
        "the previous run's nodes were deleted although this run could not write its layer"
    )


@pytest.mark.asyncio
async def test_an_incremental_store_sweeps_no_node(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Control: a hook's file set does not own the layer."""
    graph = _Graph()

    with caplog.at_level(logging.INFO, logger=node_sweep.logger.name):
        await _store(monkeypatch, graph, incremental_cleanup_fqns={f"{PID}::java_class/org.acme.Gzip"})

    assert graph.batches(), "the layer was written"
    assert graph.queries(_deletes_a_layer_node) == []
    assert _removal_lines(caplog) == []


@pytest.mark.asyncio
async def test_the_sweep_names_what_it_removed_per_label_zero_included(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    graph = _Graph(sweeps=[{"Function": 2}])

    with caplog.at_level(logging.INFO, logger=node_sweep.logger.name):
        await _store(monkeypatch, graph)

    [line] = _removal_lines(caplog)
    assert f"Layer L3_metrics removed 2 nodes it did not write again (project {PID}): " in line, line
    assert "Class 0" in line and "Function 2" in line and "Endpoint 0" in line, line


@pytest.mark.asyncio
async def test_a_count_the_reply_did_not_carry_is_unknown(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    graph = _Graph(sweeps=[None])

    with caplog.at_level(logging.INFO, logger=node_sweep.logger.name):
        await _store(monkeypatch, graph)

    [line] = _removal_lines(caplog)
    assert "removed an unknown number of nodes" in line and "Class ?" in line, line


@pytest.mark.asyncio
async def test_a_sweep_that_removed_a_whole_statement_s_worth_asks_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """One statement deletes at most `_DELETE_CHUNK` nodes, so its transaction stays bounded however
    many a run dropped; a full statement means there may be more."""
    chunk = node_sweep._DELETE_CHUNK
    graph = _Graph(sweeps=[{"Function": chunk}, {"Class": chunk - 500, "Function": 500}, {"Function": 3}])

    with caplog.at_level(logging.INFO, logger=node_sweep.logger.name):
        await _store(monkeypatch, graph)

    sweeps = [r for _, r in graph.queries(_is_node_sweep)]
    assert len(sweeps) == 3, "a statement that removed less than it may ends the sweep"
    assert all(f"LIMIT {chunk}" in r.cypher for r in sweeps)
    [line] = _removal_lines(caplog)
    assert f"removed {2 * chunk + 3} nodes" in line and f"Class {chunk - 500}, Function {chunk + 503}" in line, line


@pytest.mark.asyncio
async def test_twins_are_collapsed_after_the_sweep_and_said(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    twin = f"{PID}::java_function/org.acme.Gzip.encode"
    graph = _Graph(twins={"Function": (1, 2, [twin])})

    with caplog.at_level(logging.INFO, logger=node_sweep.logger.name):
        await _store(monkeypatch, graph)

    [(collapsed_at, collapse)] = graph.queries(_is_twin_collapse)
    assert _labels_of(collapse) == storage.LAYER_CLEANUP_LABELS["L3_metrics"]
    [(swept_at, _sweep)] = graph.queries(_is_node_sweep)
    assert collapsed_at > swept_at, "a twin of an entity the run did not write again goes with the sweep"
    lines = [r.getMessage() for r in caplog.records if "twin" in r.getMessage()]
    assert lines == [
        f"Layer store removed 2 twin Function nodes for project {PID}: 1 entity had more than one node, "
        f"e.g. ['{twin}']",
    ], lines


@pytest.mark.asyncio
async def test_the_sweep_touches_no_vector(monkeypatch: pytest.MonkeyPatch) -> None:
    """Vectors are reconciled by `_store_vectors` (unchanged text is not re-embedded, removed nodes are
    pruned); deleting them with the node would re-embed every node of the layer on every run."""
    graph = _Graph(sweeps=[{"ArchSmell": 5}])

    with patch.object(storage, "_create_vector_stub") as vector_stub:
        await _store(monkeypatch, graph, "L8_smells")

    vector_stub.assert_not_called()


def test_the_stamp_is_the_writer_s_and_not_read_back_as_a_property() -> None:
    """A plugin's `None` under the stamp's key does not unset it, and a layer loaded back from the
    graph does not carry the stamp of the store that wrote it into the next run's rows."""
    row = storage.node_row(
        NodeData(fqn=f"{PID}::x", label="Class", properties={LAYER_STORE_PROPERTY: None}), PID, layer_store="s1",
    )
    assert row.properties[LAYER_STORE_PROPERTY] == "s1"
    assert LAYER_STORE_PROPERTY not in row.absent_properties
    assert LAYER_STORE_PROPERTY not in storage._parse_stored_properties({LAYER_STORE_PROPERTY: "s1", "name": "x"})
