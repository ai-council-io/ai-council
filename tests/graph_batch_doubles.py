"""Doubles for graph-service's `BatchUpsert`, built from the sides they stand for.

`GraphServerBeforeAdr190` is the server the stand ran from 2026-09-30 13:27Z to 20:49Z: it reads
the request with the old message shape (fields 1-2, no `rows`), so a request carrying the ADR-190
document parses as empty and is answered "0 written" without an error — the mechanism itself, not
a hand-typed zero.

`GraphServer` answers as the current servicer does: rows decoded by the real codec, MERGE rows
counted as distinct `(label, fqn)`, a stamp (`existing_only`) counted only when its node is there,
an edge counted only when both its ends are. It is a double of the COUNTING, not of the store: what
a write does to a node is pinned on a real Neo4j in
`tests/integration/test_a_distill_stamp_never_creates_a_ticket_neo4j.py`.
"""

from __future__ import annotations

from dataclasses import dataclass

import betterproto
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
    CreateEdgeRequest,
    UpsertNodeRequest,
)
from ai_council_shared.graph_batch import NodeRow, decode_rows


@dataclass(eq=False, repr=False)
class RequestBeforeAdr190(betterproto.Message):
    """`BatchUpsertRequest` as graph-service read it before ADR-190: fields 1-2, no `rows`."""

    nodes: list[UpsertNodeRequest] = betterproto.message_field(1)
    edges: list[CreateEdgeRequest] = betterproto.message_field(2)


class GraphServerBeforeAdr190:
    """Answers as the pre-ADR-190 servicer did: it counts what fields 1-2 carry."""

    def __init__(self) -> None:
        self.requests = 0

    async def batch_upsert(self, request: BatchUpsertRequest, /) -> BatchUpsertResponse:
        self.requests += 1
        seen = RequestBeforeAdr190().parse(bytes(request))
        return BatchUpsertResponse(upserted_nodes=len(seen.nodes), created_edges=len(seen.edges))


class GraphServer:
    """Answers as graph-service does today, and remembers what it was sent."""

    def __init__(self, existing: tuple[str, ...] = ()) -> None:
        self.existing = set(existing)
        self.nodes: list[NodeRow] = []

    async def batch_upsert(self, request: BatchUpsertRequest, /) -> BatchUpsertResponse:
        nodes, edges = decode_rows(request.rows)
        self.nodes += nodes
        merged = {(n.label, n.fqn) for n in nodes if not n.existing_only}
        stamped = {(n.label, n.fqn) for n in nodes if n.existing_only and n.fqn in self.existing}
        self.existing |= {fqn for _label, fqn in merged}
        linked = {
            (e.source_fqn, e.edge_type, e.target_fqn)
            for e in edges
            if e.source_fqn in self.existing and e.target_fqn in self.existing
        }
        return BatchUpsertResponse(
            upserted_nodes=len(merged) + len(stamped), created_edges=len(linked),
        )


def applied_counts(rows: bytes) -> tuple[int, int]:
    """What graph-service would answer a batch of *rows* with when every node is new: (nodes, edges).

    A module-level function so a test can run it in a process of its own — decoding a batch is
    graph-service's work, and done in the sender's loop it is charged to the sender. Edges are counted as
    sent; a test that needs their ends judged uses `GraphServer`.
    """
    nodes, edges = decode_rows(rows)
    return len({(n.label, n.fqn) for n in nodes if not n.existing_only}), len(edges)
