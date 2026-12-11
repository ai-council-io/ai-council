"""A `BatchUpsert` carries its rows as one JSON document, built and read by one codec (ADR-190).

The producers stamp what a row means; the codec only has to carry it whole and refuse what it
cannot carry. So the tests below hold the two things a carrier can get wrong: a row that arrives
different from how it left (a property, an absent key, a Cyrillic value), and a document that is
accepted although the write would lose something — a key nobody reads, a value that is not text,
a request with nothing in it.
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.graph_batch import (
    MAX_REQUEST_BYTES,
    BatchPayloadError,
    EdgeRow,
    NodeRow,
    batch_upsert_requests,
    decode_rows,
)
from analysis_worker.storage import BATCH_SIZE

from tests.scale_profile import BULK_NODE_WIRE_BYTES, HEADROOM


def _node(i: int, **props: str) -> NodeRow:
    return NodeRow(
        fqn=f"pid::python_function/m.f{i}",
        label="Function",
        project_id="pid",
        properties={"name": f"f{i}", **props},
    )


def _edge(i: int) -> EdgeRow:
    return EdgeRow(
        source_fqn=f"pid::python_function/m.f{i}",
        target_fqn=f"pid::python_function/m.f{i + 1}",
        edge_type="CALLS",
        properties={"line": str(i), "provenance": "EXTRACTED"},
    )


def _decoded(requests: list) -> tuple[list[NodeRow], list[EdgeRow]]:
    nodes: list[NodeRow] = []
    edges: list[EdgeRow] = []
    for request in requests:
        got_nodes, got_edges = decode_rows(request.rows)
        nodes += got_nodes
        edges += got_edges
    return nodes, edges


def test_a_row_arrives_as_it_left() -> None:
    node = NodeRow(
        fqn="pid::python_class/m.Кэш",
        label="Class",
        project_id="pid",
        properties={"name": "Кэш", "is_test": "false", "loc": "41"},
        absent_properties=("quality_score",),
    )
    edge = _edge(1)

    nodes, edges = _decoded(batch_upsert_requests(nodes=[node], edges=[edge]))

    assert nodes == [node]
    assert edges == [edge]


def test_nodes_and_edges_never_share_a_request_and_keep_their_order() -> None:
    nodes = [_node(i) for i in range(5)]
    edges = [_edge(i) for i in range(3)]

    requests = batch_upsert_requests(nodes=nodes, edges=edges)

    kinds = []
    for request in requests:
        got_nodes, got_edges = decode_rows(request.rows)
        assert not (got_nodes and got_edges), "a request mixing nodes and edges loses 'nodes first'"
        kinds.append("nodes" if got_nodes else "edges")
    assert kinds == ["nodes", "edges"]
    assert _decoded(requests) == (nodes, edges)


def test_a_request_holds_at_most_its_bound_and_a_large_row_goes_alone() -> None:
    body = "x" * 900
    nodes = [_node(i, docstring=body) for i in range(40)]
    giant = _node(99, docstring="y" * 5_000)

    requests = batch_upsert_requests(nodes=[*nodes, giant], max_bytes=4_096)

    sizes = [len(request.rows) for request in requests]
    # The document wrapper adds a few bytes over the rows it holds.
    assert all(size <= 4_096 + 64 for size in sizes[:-1]), sizes
    assert len(requests) > 1
    last_nodes, _ = decode_rows(requests[-1].rows)
    assert last_nodes == [giant], "a row over the bound travels alone instead of being refused"
    assert _decoded(requests)[0] == [*nodes, giant]


def test_the_analysis_batch_at_the_measured_shape_needs_few_requests() -> None:
    # The mean node the stand stores (tests/scale_profile.py: BULK_NODE_WIRE_BYTES), in a batch of
    # the size the analysis sends, and at ten times the bytes: the bound splits the second into
    # more requests without letting any one of them grow past it.
    for weight, most in ((BULK_NODE_WIRE_BYTES, 2), (BULK_NODE_WIRE_BYTES * HEADROOM, 12)):
        filler = "p" * (weight - 120)
        requests = batch_upsert_requests(nodes=[_node(i, signature=filler) for i in range(BATCH_SIZE)])
        assert len(requests) <= most, (weight, len(requests))
        assert all(len(request.rows) <= MAX_REQUEST_BYTES + 64 for request in requests)


def test_no_rows_no_requests() -> None:
    assert batch_upsert_requests() == []
    assert batch_upsert_requests(nodes=[], edges=[]) == []


def test_cyrillic_travels_as_utf8_not_as_escapes() -> None:
    (request,) = batch_upsert_requests(nodes=[_node(1, title="Кэш и производная копия")])
    assert "Кэш и производная копия".encode() in request.rows
    assert b"\\u041a" not in request.rows


def test_a_property_that_is_not_text_is_refused_before_it_is_sent() -> None:
    row = NodeRow(fqn="pid::x/a", label="Function", project_id="pid", properties={"loc": 41})  # type: ignore[dict-item]
    with pytest.raises(BatchPayloadError, match="loc"):
        batch_upsert_requests(nodes=[row])


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (b"", "no rows document"),
        (b"{not json", "not a JSON document"),
        (b"[]", "not an object"),
        (json.dumps({"nodes": [], "edges": []}).encode(), "no node and no edge"),
        (json.dumps({"nodes": [], "rows": []}).encode(), "rows"),
        (json.dumps({"nodes": {}}).encode(), "not a list"),
        (
            json.dumps({"nodes": [{"fqn": "a", "label": "File", "project_id": "p", "props": {}}]}).encode(),
            "props",
        ),
        (json.dumps({"nodes": [{"label": "File", "project_id": "p"}]}).encode(), "no fqn"),
        (json.dumps({"nodes": [{"fqn": "a", "project_id": "p"}]}).encode(), "no label"),
        (
            json.dumps({"nodes": [{"fqn": "a", "label": "File", "properties": {"loc": 3}}]}).encode(),
            "loc",
        ),
        (
            json.dumps({"nodes": [{"fqn": "a", "label": "File", "absent_properties": "x"}]}).encode(),
            "absent_properties",
        ),
        (json.dumps({"edges": [{"source_fqn": "a", "target_fqn": "b"}]}).encode(), "no edge_type"),
        (
            json.dumps({"edges": [{"source_fqn": "a", "target_fqn": "b", "edge_type": "X", "weight": 1}]}).encode(),
            "weight",
        ),
    ],
)
def test_a_document_that_would_lose_something_is_refused_with_its_reason(
    payload: bytes, reason: str,
) -> None:
    with pytest.raises(BatchPayloadError, match=reason):
        decode_rows(payload)
