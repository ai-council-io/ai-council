"""While an analysis writes, graph-service still answers everyone else (ADR-190).

graph-service serves every RPC from ONE event loop, and whatever that loop spends in one
uninterrupted slice, every other caller waits for — the Read/Edit hook's `GetContextForPath`
first among them, since it is on an agent's critical path. Measured 2026-09-30 on the stand
(knowledge/note/2ca89877bc8746ffbc4b5d5a60d49023): while an analysis wrote, that read's p99 was up
to 25 s and graph-service's CPU sat at ~0.95. The cause: betterproto parsed each `BatchUpsert`
in pure Python inside the loop — 1 753 ms for the 2 000 nodes an analysis sends.

So this drives the REAL path: the analysis's own sender (`analysis_worker.storage._store_graph`)
over a real TCP gRPC channel into the real servicer behind a real grpclib server, which runs in a
PROCESS of its own — the loop a probe then watches, as graph-service's would be watched, by the
CPU time of its longest step (`tests/graph_service_process.py` says why a process, and why CPU
time). Only Neo4j is a double: the store is not what held the loop (its I/O is awaited), and what
the driver packs per statement is held on real Neo4j by
`tests/integration/test_a_bulk_write_leaves_reads_responsive_neo4j.py`.

The volume: four batches of the sender's own size at once, the concurrency it sends nodes with,
and edges after them — node weight from `tests/scale_profile.py`, at the measured mean and at ten
times it. What a project's size multiplies is the NUMBER of such batches, and the stall of each is
what a reader waits for, so the bound is per step. Seen red on HEAD 42d1a7a5 (repeated message
fields) and with the startup freeze of `serve_grpc` removed — numbers at `LONGEST_STEP_S`.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from ai_council_plugins.context import EdgeData, NodeData
from analysis_worker import storage

from tests.graph_service_process import GraphServiceProcess
from tests.scale_profile import BULK_NODE_WIRE_BYTES, HEADROOM

PID = "12e860e7-5b33-4bdf-969b-978719d3c8af"
#: The longest step graph-service's loop may compute while an analysis writes. Measured
#: 2026-09-30 with this probe (load average ~18 on 16 cores): 24–30 ms at the mean node, 11–14 ms at
#: ten times it; without `serve_grpc`'s startup freeze one full garbage collection took 76–260 ms,
#: and HEAD 42d1a7a5's repeated message fields 1 662–2 490 ms. So the bound catches both.
LONGEST_STEP_S = 0.06


def _nodes(count: int, weight: int) -> list[NodeData]:
    signature = "s" * max(weight - 420, 16)
    return [
        NodeData(
            fqn=f"{PID}::java_method/org.keycloak.services.resources.admin.RealmAdminResource.m{i}(String,int)",
            label="Function",
            properties={
                "name": f"m{i}",
                "file_path": f"keycloak/services/src/main/java/org/keycloak/x/File{i % 97}.java",
                "start_line": 100 + i,
                "end_line": 140 + i,
                "loc": 41,
                "complexity": 7,
                "signature": signature,
                "visibility": "public",
                "language": "java",
            },
        )
        for i in range(count)
    ]


def _edges(count: int) -> list[EdgeData]:
    return [
        EdgeData(
            source_fqn=f"{PID}::java_method/a.B.m{i}()",
            target_fqn=f"{PID}::java_method/c.D.n{i}()",
            edge_type="CALLS",
            properties={"line": i},
        )
        for i in range(count)
    ]


@pytest.mark.parametrize("weight", [BULK_NODE_WIRE_BYTES, BULK_NODE_WIRE_BYTES * HEADROOM])
async def test_an_analysis_batch_does_not_hold_graph_services_loop(weight: int) -> None:
    nodes = _nodes(4 * storage.BATCH_SIZE, weight)
    edges = _edges(storage.BATCH_SIZE)

    with GraphServiceProcess() as graph, patch.object(
        storage.settings, "graph_service_host", graph.address,
    ):
        await storage._store_graph(
            PID, nodes, edges, layer_key="L3_metrics", incremental_cleanup_fqns=set(),
        )
        worst, stored_nodes, stored_edges = graph.finish()

    # The positive control first: every row reached the store, so the batches did cross.
    assert (stored_nodes, stored_edges) == (len(nodes), len(edges))
    assert worst < LONGEST_STEP_S, (
        f"one step of graph-service's loop computed {worst * 1000:.0f} ms, serving nobody else, while an "
        f"analysis wrote {len(nodes)} nodes of ~{weight} bytes — every read queued behind it "
        f"(bound {LONGEST_STEP_S * 1000:.0f} ms)"
    )
