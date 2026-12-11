"""The graph's primitives: upsert a node, create an edge, a batch upsert, and the generic
``Query`` RPC, which runs a statement only after ``query_guard`` has judged it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
    CreateEdgeRequest,
    CreateEdgeResponse,
    QueryRequest,
    QueryResponse,
    UpsertNodeRequest,
    UpsertNodeResponse,
)
from ai_council_shared.graph_batch import BatchPayloadError, NodeRow, decode_rows
from ai_council_shared.graph_query import encode_rows
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.query_guard import _parse_query_params, _project_is_bound, _refuse_governed_reach
from graph_service.repository import Neo4jRepository, create_absent_nodes

logger = logging.getLogger(__name__)


#: Keys no producer statement may remove: the node's identity and its tenant boundary. A node
#: without `project_id` falls out of every project-scoped read at once.
_UNREMOVABLE_PROPERTIES = frozenset({"fqn", "project_id"})


async def _write_node_rows(repo: Neo4jRepository, nodes: Sequence[NodeRow]) -> int:
    """Write one request's node rows, grouped by label, each by the write its promise names.

    MERGE first; then create-only rows (`create_only`, an overlay's stub — KR-17), which create a
    node only where none stands, so a stub after the real node in one request leaves it real; then
    stamps (`existing_only`), which never create one, so a stamp on a node the same request creates
    still lands on it. The answer is the distinct nodes written, found or created.
    """
    by_write: dict[str, dict[str, list[dict[str, Any]]]] = {"merge": {}, "create_absent": {}, "stamp": {}}
    for node in nodes:
        # Never let properties overwrite the canonical fqn set by MERGE; plugins may include a short
        # "fqn" in properties (e.g. namespace name) which would clobber the project-prefixed FQN.
        props = _node_properties(node.properties, node.absent_properties, node.project_id)
        props.pop("fqn", None)
        write = "stamp" if node.existing_only else "create_absent" if node.create_only else "merge"
        by_write[write].setdefault(node.label, []).append({"fqn": node.fqn, "properties": props})
    written = 0
    for write, by_label in by_write.items():
        for label, rows in by_label.items():
            if write == "create_absent":
                written += await create_absent_nodes(repo, label, rows)
            else:
                written += await (repo.batch_update_existing if write == "stamp" else repo.batch_upsert)(label, rows)
    return written


def _node_properties(
    properties: Mapping[str, str], absent_properties: Iterable[str], project_id: str,
) -> dict[str, Any]:
    """The properties one node write sets — and, as `None`, the ones it REMOVES.

    Both writes run `SET n += $properties`, and a map entry whose value is null removes that key
    from the node. A key the producer names in `absent_properties` therefore becomes `None` here,
    so a value an earlier analysis stored cannot outlive the moment it stopped being true. What
    this does NOT do: remove `fqn` or `project_id` (identity), or remove a key the same request
    also sends — a contradiction keeps the value, because dropping data on a producer defect is
    the only outcome that loses information.
    """
    props: dict[str, Any] = dict(properties)
    for key in absent_properties:
        if key not in _UNREMOVABLE_PROPERTIES and key not in props:
            props[key] = None
    if project_id:
        props["project_id"] = project_id
    return props


class GraphPrimitiveRpcs:
    """Node, edge, batch and query primitives over the servicer's repository."""

    _repo: Neo4jRepository

    async def upsert_node(
        self, upsert_node_request: UpsertNodeRequest,
    ) -> UpsertNodeResponse:
        req = upsert_node_request
        props = _node_properties(req.properties, req.absent_properties, req.project_id)
        logger.debug("upsert_node: label=%s, fqn=%s", req.label, req.fqn.value)
        await self._repo.upsert_node(req.label, req.fqn.value, props)
        return UpsertNodeResponse()

    async def create_edge(
        self, create_edge_request: CreateEdgeRequest,
    ) -> CreateEdgeResponse:
        req = create_edge_request
        props = dict(req.properties) if req.properties else None
        logger.debug(
            "create_edge: %s -[%s]-> %s",
            req.source_fqn.value, req.edge_type, req.target_fqn.value,
        )
        await self._repo.create_edge(
            req.source_fqn.value, req.target_fqn.value, req.edge_type, props,
        )
        return CreateEdgeResponse()

    async def batch_upsert(
        self, batch_upsert_request: BatchUpsertRequest,
    ) -> BatchUpsertResponse:
        """Write one bulk batch — its rows arrive as ONE JSON document (ADR-190).

        The document is the whole reason this handler is cheap to be handed: betterproto parsed
        the retired repeated fields in pure Python on this service's only event loop, 1.75 s for
        the 2 000 nodes an analysis sends, and every other caller waited. `decode_rows` refuses a
        document that would lose something, and the refusal reaches the sender as
        INVALID_ARGUMENT with the row and key it names.
        """
        try:
            nodes, edges = decode_rows(batch_upsert_request.rows)
        except BatchPayloadError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"batch_upsert: {exc}") from exc
        upserted_nodes = await _write_node_rows(self._repo, nodes)
        created_edges = 0

        # Group edges by rel_type for UNWIND batch MERGE
        edges_by_type: dict[str, list[dict[str, Any]]] = {}
        for edge in edges:
            edges_by_type.setdefault(edge.edge_type, []).append({
                "source_fqn": edge.source_fqn,
                "target_fqn": edge.target_fqn,
                "properties": dict(edge.properties),
            })
        for rel_type, rows in edges_by_type.items():
            created_edges += await self._repo.batch_create_edges(rel_type, rows)

        # Written AGAINST requested, both on one line. The previous log printed
        # `len(req.nodes)` alone — the INPUT restated as if it were a result, so
        # "12 asked, 12 written" and "12 asked, 0 written" produced the same
        # sentence. An edge is dropped whenever either end is missing from the
        # graph, and that is the case this line exists to make visible.
        #
        # Read the two halves differently: the node ratio is 1:1 whenever the
        # query runs (MERGE yields a node per row), so only the EDGE ratio can
        # actually diverge. A node line reading n/n says the write executed, not
        # that it was right.
        logger.info(
            "batch_upsert: %d/%d nodes written, %d/%d edges written",
            upserted_nodes, len(nodes), created_edges, len(edges),
        )
        return BatchUpsertResponse(
            upserted_nodes=upserted_nodes, created_edges=created_edges,
        )

    async def query(self, query_request: QueryRequest) -> QueryResponse:
        req = query_request
        logger.debug("query: %s", req.cypher[:100])
        params = _parse_query_params(dict(req.parameters))
        if not req.project_id:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "query: project_id is required; a graph query is bounded by a project",
            )
        if not _project_is_bound(req.project_id, params):
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                f"query: project_id {req.project_id!r} is not bound to any parameter, "
                f"so the query cannot be constrained by it; pass it (or an overlay of "
                f"it) as a parameter the Cypher filters on",
            )
        # Both halves of the label boundary, in one call so nothing can run one without the
        # other — they contradicted each other for as long as they were two (see
        # `_refuse_governed_reach`). After the cheap argument checks above, because this one
        # costs a round-trip to the planner.
        await _refuse_governed_reach(self._repo, req.cypher, params)
        # The access mode is DECLARED by the caller and enforced by Neo4j: in read
        # mode the server refuses any write itself, so this service does not carry a
        # list of destructive clauses that Cypher will outgrow (audit AF-241).
        results = (
            await self._repo.query(req.cypher, **params) if req.write
            else await self._repo.query_readonly(req.cypher, params)
        )
        # One document for the whole reply, values in their own JSON types (ADR-218): a map per row
        # cost every caller ~70 us a field to decode, in its event loop.
        columns = list(results[0].keys()) if results else []
        return QueryResponse(rows=encode_rows(results), columns=columns)
