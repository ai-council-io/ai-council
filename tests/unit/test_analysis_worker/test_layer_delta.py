"""Bounds and recovery of hot graph reconciliation."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_plugins.context import EdgeData, NodeData
from ai_council_shared.graph_batch import MAX_REQUEST_BYTES
from analysis_worker import storage
from analysis_worker.layer_delta import changed_rows, layer_stamps, reuse_unchanged_rows

from tests.graph_query_doubles import query_reply
from tests.scale_profile import HEADROOM, LARGEST_LABEL_IN_ONE_PROJECT

LAYER = "L3_metrics"


def _function(i: int) -> NodeData:
    return NodeData(fqn=f"p::python_function/sample.part{i}.run", label="Function", properties={})


def test_one_removal_changes_only_one_partition_even_after_a_full_store() -> None:
    size = HEADROOM * LARGEST_LABEL_IN_ONE_PROJECT
    labels = storage.LAYER_CLEANUP_LABELS[LAYER]
    before = layer_stamps(LAYER, labels, map(_function, range(size)), [])
    with reuse_unchanged_rows():
        after = layer_stamps(LAYER, labels, map(_function, reversed(range(1, size))), [])
    live = json.loads(after.live_stamps())
    assert before.stamp(_function(0)) not in live
    assert len(live) > 1
    assert len(after.live_stamps()) < MAX_REQUEST_BYTES
    assert len(set(json.loads(before.live_stamps())) - set(live)) == 1
    assert sum(before.stamp(_function(i)) == after.stamp(_function(i)) for i in range(1, 1001)) > 990


def test_a_property_edit_preserves_membership_and_an_enrichment_keeps_the_owner_stamp() -> None:
    node = _function(1)
    edge = EdgeData(source_fqn=node.fqn, edge_type="CALLS", target_fqn=_function(2).fqn, properties={})
    with reuse_unchanged_rows():
        before = layer_stamps(LAYER, ["Function"], [node], [edge])
        node.properties["name"] = "new"
        edge.properties["line"] = 4
        after = layer_stamps(LAYER, ["Function"], [node], [edge])
        other = layer_stamps("L6_conventions", [], [node], [])
    assert before.stamp(node) == after.stamp(node) != ""
    assert before.stamp(edge) == after.stamp(edge) != ""
    assert other.stamp(node) == ""


@pytest.mark.asyncio
async def test_comparison_respects_the_byte_limit_and_never_skips_an_unverified_row() -> None:
    graph = MagicMock()
    graph.query = AsyncMock(side_effect=[query_reply({"changed": []}), query_reply()])
    nodes = [_function(i) for i in range(3)]
    for i, node in enumerate(nodes):
        node.properties["body"] = "x" * (MAX_REQUEST_BYTES // 2 if i < 2 else MAX_REQUEST_BYTES)
    with reuse_unchanged_rows():
        stamps = layer_stamps(LAYER, ["Function"], nodes, [])
        rows = [storage.node_row(node, "p", layer_store=stamps.stamp(node)) for node in nodes]
        assert await changed_rows(graph, "p", rows, stamps) == rows[1:]
        assert graph.query.await_count == 2
        for request in graph.query.await_args_list:
            assert len(request.args[0].parameters["rows"].encode()) <= MAX_REQUEST_BYTES
    assert await changed_rows(graph, "p", rows, stamps) == rows
    assert graph.query.await_count == 2


@pytest.mark.asyncio
async def test_two_values_for_one_key_keep_the_last_write_even_when_it_matches_the_database() -> None:
    graph = MagicMock()
    graph.query = AsyncMock(return_value=query_reply({"changed": [0]}))
    nodes = [_function(1), _function(1)]
    nodes[0].properties["name"] = "first"
    nodes[1].properties["name"] = "last"
    stamps = layer_stamps(LAYER, ["Function"], nodes, [])
    rows = [storage.node_row(node, "p", layer_store=stamps.stamp(node)) for node in nodes]
    with reuse_unchanged_rows():
        assert await changed_rows(graph, "p", rows, stamps) == rows
