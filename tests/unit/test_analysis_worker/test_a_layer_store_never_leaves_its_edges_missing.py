"""A layer store replaces its edges write-first: the old edge stays until the new run has written.

Measured 2026-09-30 on the stand, keycloak/keycloak re-analysed for every upstream commit: the store
of a layer deleted EVERY edge of the kinds the layer owns (`LAYER_EDGE_SPECS`) project-wide, then
wrote the layer's nodes, then its edges — L1 (`CONTAINS`, `MAPPED_TO`) about 11 s later, L3
(`DEFINES`, `HAS_METHOD`, `CALLS`, … 333 382 edges) about 95 s later. For that long every reader saw
the graph without them: a path read reached the file and none of what it defines, so
`check_conventions_before_editing` answered "0 rules" and listed the file's own knowledge as "not
bound here" (a call at 21:33:29Z inside the L3 store of a run), `find_usages` found no callers.

The store now writes every edge with a stamp of its own and only then sweeps the layer's edge kinds
of whatever does not carry the stamp: an edge the run emits again is never absent, an edge it no
longer emits goes a moment later. What these tests pin, against a double of graph-service that
records every call in order:

* the sweep comes after the last edge batch, and it deletes only edges without THIS store's stamp;
* every edge row carries the same stamp;
* a store whose edges could not be written sweeps nothing — the previous run's edges stay rather
  than a half-written layer losing the rest;
* an incremental store (a hook's file set) sweeps nothing, as before: it does not own the layer;
* every sweep says what it removed in one line, zero included, and a count it could not read is
  said to be unknown — a sweep allowed to stay quiet cannot be told from one that never ran.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_proto.ai_council.graph.v1 import BatchUpsertResponse, QueryResponse
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY, decode_rows
from analysis_worker import edge_sweep, storage
from grpclib.const import Status
from grpclib.exceptions import GRPCError

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"
L3_KINDS = {rel for rel, _ in storage.LAYER_EDGE_SPECS["L3_metrics"]}


class _Graph:
    """graph-service as a layer store meets it: every query and every batch, in the order sent.

    A sweep is answered with ``swept`` — per edge kind, ``None`` for a reply with no row — built by
    graph-service's own codec (`tests.graph_query_doubles`).
    """

    def __init__(
        self, *, refuse_edges: bool = False, swept: dict[str, int | None] | None = None,
    ) -> None:
        self.refuse_edges = refuse_edges
        self.swept = swept or {}
        self.events: list[tuple[str, Any]] = []

    async def query(self, request: Any, **_kw: Any) -> QueryResponse:  # noqa: ANN401
        self.events.append(("query", request))
        kind = re.search(r"\[r:(\w+)\]", request.cypher)
        if "DELETE r" in request.cypher and kind:
            count = self.swept.get(kind.group(1), 0)
            if count is None:
                return query_reply()
            return query_reply({"swept": count})
        return query_reply()

    async def batch_upsert(self, request: Any, **_kw: Any) -> BatchUpsertResponse:  # noqa: ANN401
        nodes, edges = decode_rows(request.rows)
        if edges and self.refuse_edges:
            raise GRPCError(Status.INVALID_ARGUMENT, "an edge row is malformed")
        self.events.append(("batch", (nodes, edges)))
        return BatchUpsertResponse(upserted_nodes=len(nodes), created_edges=len(edges))

    def edge_kind_deletes(self) -> list[tuple[int, Any]]:
        """The queries that delete edges of a kind L3 owns, with their position."""
        return [
            (i, request) for i, (kind, request) in enumerate(self.events)
            if kind == "query" and "DELETE r" in request.cypher
            and any(re.search(rf"\[r:{rel}\]", request.cypher) for rel in L3_KINDS)
        ]

    def edge_batches(self) -> list[tuple[int, list[Any]]]:
        return [(i, batch[1]) for i, (kind, batch) in enumerate(self.events) if kind == "batch" and batch[1]]


def _layer() -> tuple[list[NodeData], list[EdgeData]]:
    cls = f"{PID}::java_class/org.acme.Gzip"
    method = f"{PID}::java_function/org.acme.Gzip.encode"
    helper = f"{PID}::java_function/org.acme.Gzip.flush"
    nodes = [
        NodeData(fqn=cls, label="Class", properties={"name": "Gzip"}),
        NodeData(fqn=method, label="Function", properties={"name": "encode"}),
        NodeData(fqn=helper, label="Function", properties={"name": "flush"}),
    ]
    edges = [
        EdgeData(source_fqn=cls, target_fqn=method, edge_type="HAS_METHOD", properties={}),
        EdgeData(source_fqn=cls, target_fqn=helper, edge_type="HAS_METHOD", properties={}),
        EdgeData(source_fqn=method, target_fqn=helper, edge_type="CALLS", properties={"line": 12}),
    ]
    return nodes, edges


async def _store(monkeypatch: pytest.MonkeyPatch, graph: _Graph, **kwargs: Any) -> Any:  # noqa: ANN401
    monkeypatch.setattr(storage, "create_stub", lambda *_a, **_k: (graph, MagicMock()))
    monkeypatch.setattr(storage, "close_channel_safely", AsyncMock())
    nodes, edges = _layer()
    return await storage._store_graph(PID, nodes, edges, layer_key="L3_metrics", **kwargs)


@pytest.mark.asyncio
async def test_the_layer_s_edges_are_swept_only_after_every_edge_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()

    await _store(monkeypatch, graph)

    batches = graph.edge_batches()
    sweeps = graph.edge_kind_deletes()
    assert batches, "the layer's edges were written"
    assert {m.group(1) for _, q in sweeps for m in [re.search(r"\[r:(\w+)\]", q.cypher)] if m} == L3_KINDS, (
        "every edge kind the layer owns is swept"
    )
    last_batch = max(i for i, _ in batches)
    assert all(i > last_batch for i, _ in sweeps), (
        "an edge kind was deleted before the layer's edges were written — every reader sees the "
        "graph without them until the write catches up"
    )
    stamps = {edge.properties.get(LAYER_STORE_PROPERTY) for _, rows in batches for edge in rows}
    assert len(stamps) == 1 and "" not in stamps and None not in stamps, (
        f"every edge row carries the same stamp of this store: {stamps}"
    )
    [stamp] = stamps
    for _, request in sweeps:
        assert LAYER_STORE_PROPERTY in request.cypher, "the sweep deletes only what this store did not write"
        assert stamp in request.parameters.values(), "…and it is told which store that is"


@pytest.mark.asyncio
async def test_a_store_whose_edges_could_not_be_written_sweeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph(refuse_edges=True)

    with pytest.raises(GRPCError):
        await _store(monkeypatch, graph)

    assert graph.edge_kind_deletes() == [], (
        "the previous run's edges were deleted although this run could not write its own"
    )


@pytest.mark.asyncio
async def test_an_incremental_store_sweeps_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Control: a hook's file set does not own the layer, and never refreshed its edges."""
    graph = _Graph()

    with caplog.at_level(logging.INFO, logger=edge_sweep.logger.name):
        await _store(monkeypatch, graph, incremental_cleanup_fqns={f"{PID}::java_class/org.acme.Gzip"})

    assert graph.edge_batches(), "the edges were written"
    assert graph.edge_kind_deletes() == []
    assert _sweep_lines(caplog) == [], "a store that swept nothing said it swept"


def _sweep_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "no longer emits" in r.getMessage()]


@pytest.mark.asyncio
async def test_every_sweep_says_what_it_removed_zero_included(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """A sweep that removes nothing still says so: its silence would read like a sweep that never
    ran, and the stand's first look at ADR-193 could not tell the two apart."""
    graph = _Graph()

    with caplog.at_level(logging.INFO, logger=edge_sweep.logger.name):
        await _store(monkeypatch, graph)

    [line] = _sweep_lines(caplog)
    assert "Layer L3_metrics swept 0 edges it no longer emits" in line, line
    assert all(f"{rel} 0" in line for rel in L3_KINDS), f"every kind is named with its count: {line}"


@pytest.mark.asyncio
async def test_a_sweep_names_what_it_removed_per_kind(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    graph = _Graph(swept={"HAS_METHOD": 2, "CALLS": 1})

    with caplog.at_level(logging.INFO, logger=edge_sweep.logger.name):
        await _store(monkeypatch, graph)

    [line] = _sweep_lines(caplog)
    assert "swept 3 edges it no longer emits" in line, line
    assert "HAS_METHOD 2" in line and "CALLS 1" in line, line


@pytest.mark.asyncio
async def test_a_count_the_sweep_could_not_read_is_unknown_not_zero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    graph = _Graph(swept={"HAS_METHOD": None})

    with caplog.at_level(logging.INFO, logger=edge_sweep.logger.name):
        await _store(monkeypatch, graph)

    [line] = _sweep_lines(caplog)
    assert "swept an unknown number of edges" in line, line
    assert "HAS_METHOD ?" in line, line
