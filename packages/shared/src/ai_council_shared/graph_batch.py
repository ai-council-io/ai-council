"""One bulk graph write on the wire: the nodes and edges of a `BatchUpsert` as ONE JSON document.

**What this does NOT do.** It carries rows and decides nothing about what they mean: the marks a
row carries — the analysis origin, `is_test`, an edge's provenance — are stamped by the producers
(`analysis_worker.storage.node_row`, `orchestrator_service.ticket_graph`), and how a row is
written is graph-service's business. It keeps the carrier the proto map was — every property
value is a string, so a boolean arrives spelled as its producer spelled it. And it bounds a
request by the bytes it holds (`MAX_REQUEST_BYTES`, a single row over it goes alone), not by
what the store will make of it: a transaction too big for Neo4j's memory pool is still
`analysis_worker.storage.send_in_batches`'s answer.

## Why a document and not `repeated UpsertNodeRequest` (ADR-190)

grpclib hands a request to betterproto, and betterproto parses it in pure Python on
graph-service's only event loop. A node message with its `map<string, string>` costs ~0.9 ms to
parse: 1 753 ms for the 2 000-node batch an analysis sends, 595 ms for 2 000 edges, measured
2026-09-30 in the graph-service container (Python 3.11.16, `BatchUpsertRequest().parse(data)`).
An analysis sends up to four at once, and every request queued behind them — the Read/Edit
hook's `GetContextForPath` among them, whose p99 reached 25 s while an analysis wrote.
`json.loads` of the same rows takes 7.6 ms.

The decoder is strict. A document of the wrong shape, a key it does not know, a property value
that is not a string, a document with no rows: each is refused, and the refusal names the row
and the key. A key dropped in silence is a node written without it, and an empty document is a
sender that predates this contract writing nothing while being told it succeeded.

## The other direction of the same skew: a server that predates the document

The strict decoder protects a NEW server from an OLD sender. The reverse is invisible to it: a
graph-service older than this module does not know field 3, parses the request as empty and
answers "0 written" with no error. On 2026-09-30 the orchestrator ran this module against such a
server from 16:10Z to 20:49Z, and 816 tickets were recorded as projected that the graph never
received. So `upsert_rows` reads the server's answer: a request carrying node rows to MERGE that
comes back with zero nodes written did not happen, and it raises `BatchNotAppliedError`.

## Stamps: properties for a node that must already exist

A row marked `existing_only` sets its properties on the node with its fqn and label and never
creates one — the shape of a write that only annotates a projection someone else made (a ticket's
distillation state). A MERGE there turns "the node is missing" into a husk carrying only the
stamp, which every reader then shows as a node. Stamps travel in requests of their own, because
matching nothing is a legitimate answer for them and the zero check must not read it.

## Create-only: a node only where none stands

A row marked `create_only` is the opposite promise: it creates its node when no node has its fqn
and label, and leaves one that is there untouched. It is the shape of a row kept only so an edge
has an end — an overlay's stub (`analysis_worker.storage.overlay_difference`). A MERGE there wrote
the stub's mark onto a real node an earlier pass had written, and every reader of the line then
dropped that node as a husk (KR-17: 79 060 real nodes so marked across ai_council's overlays on
2026-10-23). It travels with the node rows — MERGE yields a node either way, so the zero check
holds for it — and a row cannot be both `create_only` and `existing_only`: one says "never
create", the other "only create", and a store would have to guess which was meant.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest, BatchUpsertResponse
from grpclib.const import Status
from grpclib.exceptions import GRPCError

__all__ = [
    "LAYER_STORE_PROPERTY",
    "MAX_REQUEST_BYTES",
    "BatchNotAppliedError",
    "BatchPayloadError",
    "EdgeRow",
    "NodeRow",
    "Written",
    "batch_upsert_requests",
    "decode_rows",
    "upsert_rows",
]

logger = logging.getLogger(__name__)

#: The most row bytes one request carries. Decoding is one uninterrupted slice of graph-service's
#: event loop, and its cost is the document's size: 1 290 KiB decode in 7.6 ms (2026-09-30,
#: graph-service container), so 2 MiB holds the loop ~12 ms. The analysis's 2 000 rows fit in
#: one request at the measured ~610 bytes per node; rows carrying ten times that are split.
MAX_REQUEST_BYTES = 2 * 1024 * 1024


class BatchPayloadError(ValueError):
    """A batch document that does not say what a write needs; the message names what is wrong."""


class BatchNotAppliedError(GRPCError):
    """graph-service answered a request of node rows to MERGE with nothing written.

    What it does NOT catch, by construction: a request carrying only edges (zero is a legitimate
    answer when their ends are missing) and a request of `existing_only` stamps (zero is a
    legitimate answer when the nodes are missing) — a server that did not read the document looks
    the same there. Every writer sends nodes before the edges between them, so in practice the
    node request is where a server that cannot read the document is caught. Nor does it judge a
    count below the rows sent: the server counts DISTINCT nodes, so "fewer" is the sender's own
    duplicate fqns, which are the sender's to judge.

    Why zero is decisive: the write is one transaction and MERGE yields a node for every row, so a
    server that ran it reports at least one node for a non-empty request. A server that answers
    zero did not run it — measured 2026-09-30, a graph-service older than ADR-190 does not know
    the `rows` field, parses the request as empty and replies "0 written" without an error.

    A `GRPCError` (UNIMPLEMENTED) so that every writer's existing `except GRPCError` treats it as
    the failed write it is, the way `OutboundUrlUnresolvedError` stayed an `OutboundUrlRefusedError`.
    """

    def __init__(self, sent: int) -> None:
        super().__init__(
            Status.UNIMPLEMENTED,
            f"graph-service wrote 0 of {sent} node row(s) of a BatchUpsert: it did not read the "
            "request's `rows` document, which a graph-service older than its clients (ADR-190) "
            "does not know. Nothing was written; run graph-service on the code its clients run.",
        )
        self.sent = sent


@dataclass(frozen=True, slots=True)
class NodeRow:
    """One node to MERGE by `fqn` under `label` — or, with `existing_only`, to stamp.

    `absent_properties` are the keys the producer states the node does NOT have: the store
    removes each one, because a property map has no null and `SET n += $properties` keeps every
    key it is not handed.

    `existing_only` sets the properties on the node with this fqn and label only if it already
    exists, and never creates it. Use it for a write that annotates a node another writer
    projects: MERGE would turn a missing node into a husk that carries nothing but the stamp.

    `create_only` creates the node with these properties only if no node with this fqn and label
    exists, and leaves an existing one as it is. Use it for a row kept only so an edge has an end:
    MERGE would write the husk's marks onto the real node standing there.
    """

    fqn: str
    label: str
    project_id: str
    properties: Mapping[str, str] = field(default_factory=dict)
    absent_properties: tuple[str, ...] = ()
    existing_only: bool = False
    create_only: bool = False


#: The edge property that names the layer store which last wrote an edge, and its layer
#: (`analysis_worker.storage.layer_store_stamp`). A store writes its layer's edges first and then sweeps
#: the layer's edge kinds of everything its layer wrote WITHOUT its own stamp
#: (`analysis_worker.storage._sweep_layer_edges`), so an edge the run emits again is never absent
#: from the graph while the store runs. A writer's stamp, not content: edge history leaves it out
#: of an edge's hash (`graph_service.domain.edge_versioning`), or every run would change every edge.
LAYER_STORE_PROPERTY = "layer_store"


@dataclass(frozen=True, slots=True)
class EdgeRow:
    """One edge to MERGE between two nodes that must already exist."""

    source_fqn: str
    target_fqn: str
    edge_type: str
    properties: Mapping[str, str] = field(default_factory=dict)


_NODE_KEYS = frozenset(
    {"fqn", "label", "project_id", "properties", "absent_properties", "existing_only", "create_only"},
)
_EDGE_KEYS = frozenset({"source_fqn", "target_fqn", "edge_type", "properties"})
_DOCUMENT_KEYS = frozenset({"nodes", "edges"})


def _checked_properties(properties: Mapping[str, str], where: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in properties.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise BatchPayloadError(
                f"{where}: property {key!r} is {type(value).__name__}, not a string — graph "
                "properties travel as text, and the producer decides the spelling",
            )
        out[key] = value
    return out


def _node_json(row: NodeRow) -> str:
    where = f"node {row.fqn!r}"
    _one_promise(row.existing_only, row.create_only, where)
    document: dict[str, Any] = {
        "fqn": row.fqn,
        "label": row.label,
        "project_id": row.project_id,
        "properties": _checked_properties(row.properties, where),
    }
    if row.absent_properties:
        document["absent_properties"] = list(row.absent_properties)
    # Written only when set, so a plain row stays byte-for-byte what a server that predates the
    # flag reads; such a server refuses a stamp outright (unknown key) rather than MERGEing it.
    if row.existing_only:
        document["existing_only"] = True
    if row.create_only:
        document["create_only"] = True
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"))


def _one_promise(existing_only: bool, create_only: bool, where: str) -> None:
    """A row may promise "never create" or "only create", not both — the store would have to guess."""
    if existing_only and create_only:
        raise BatchPayloadError(
            f"{where} is both existing_only and create_only: one never creates its node, the other "
            "only creates it, and the store cannot tell which the sender meant",
        )


def _edge_json(row: EdgeRow) -> str:
    where = f"edge {row.source_fqn!r} -[{row.edge_type}]-> {row.target_fqn!r}"
    document = {
        "source_fqn": row.source_fqn,
        "target_fqn": row.target_fqn,
        "edge_type": row.edge_type,
        "properties": _checked_properties(row.properties, where),
    }
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"))


def _document(nodes: Sequence[str], edges: Sequence[str]) -> bytes:
    return ('{"nodes":[' + ",".join(nodes) + '],"edges":[' + ",".join(edges) + "]}").encode()


_RequestKind = Literal["nodes", "stamps", "edges"]


@dataclass(frozen=True, slots=True)
class _Planned:
    kind: _RequestKind
    request: BatchUpsertRequest
    rows: int


def _name_collisions(nodes: Sequence[NodeRow]) -> None:
    """Log the node rows of one write that name the same (label, fqn) — two entities named alike.

    graph-service MERGEs a row by that key, so a second row becomes the first one's node and its
    properties overwrite the first's. Counted over the whole write, not per request: rows of one
    key split across requests are each counted by the server and never show as "fewer written".
    Stamps are left out — a stamp on a node the same write creates is how a writer marks it.
    """
    keys = Counter((row.label, row.fqn) for row in nodes if not row.existing_only)
    repeated = {key: count for key, count in keys.items() if count > 1}
    if not repeated:
        return
    extra = sum(count - 1 for count in repeated.values())
    by_label = Counter()
    for (label, _), count in repeated.items():
        by_label[label] += count - 1
    examples = ", ".join(fqn for _, fqn in sorted(repeated, key=lambda key: -repeated[key])[:3])
    logger.warning(
        "graph write: %d row(s) share their (label, fqn) with another row of the same write (%s), "
        "e.g. %s — the graph keeps one node per key and the later row's properties win: the sender "
        "named two entities alike",
        extra, ", ".join(f"{label} {count}" for label, count in by_label.most_common()), examples,
    )


def _plan(
    nodes: Sequence[NodeRow], edges: Sequence[EdgeRow], max_bytes: int,
) -> list[_Planned]:
    _name_collisions(nodes)
    kinds: tuple[tuple[_RequestKind, list[str]], ...] = (
        ("nodes", [_node_json(row) for row in nodes if not row.existing_only]),
        ("stamps", [_node_json(row) for row in nodes if row.existing_only]),
        ("edges", [_edge_json(row) for row in edges]),
    )
    planned: list[_Planned] = []
    for kind, encoded in kinds:
        batch: list[str] = []
        size = 0
        for text in encoded:
            weight = len(text.encode()) + 1
            if batch and size + weight > max_bytes:
                planned.append(_Planned(kind, _request(kind, batch), len(batch)))
                batch, size = [], 0
            batch.append(text)
            size += weight
        if batch:
            planned.append(_Planned(kind, _request(kind, batch), len(batch)))
    return planned


def batch_upsert_requests(
    nodes: Sequence[NodeRow] = (),
    edges: Sequence[EdgeRow] = (),
    *,
    max_bytes: int = MAX_REQUEST_BYTES,
) -> list[BatchUpsertRequest]:
    """The requests that carry these rows, in order, each holding at most `max_bytes` of rows.

    No rows, no requests: a caller loops over the answer and sends nothing for an empty batch,
    which graph-service would refuse. A row larger than `max_bytes` travels alone rather than
    being refused — the bound is on how long one decode holds graph-service's loop, and one row
    cannot be divided. Nodes, stamps and edges never share a request, and go in that order: a
    producer's "nodes, then the edges between them" is kept, and a stamp may land on a node the
    same call creates.

    Raises `BatchPayloadError` for a property value that is not a string, before anything is sent.
    """
    return [planned.request for planned in _plan(nodes, edges, max_bytes)]


class _BatchWriter(Protocol):
    """The one RPC a sender needs — graph-service's stub, or a test's double of it."""

    def batch_upsert(
        self, batch_upsert_request: BatchUpsertRequest, /,
    ) -> Awaitable[BatchUpsertResponse]: ...


@dataclass(frozen=True, slots=True)
class Written:
    """What graph-service says it wrote: distinct nodes, and edges whose two ends existed."""

    nodes: int = 0
    edges: int = 0


async def upsert_rows(
    stub: _BatchWriter,
    *,
    nodes: Sequence[NodeRow] = (),
    edges: Sequence[EdgeRow] = (),
) -> Written:
    """Send the rows in the requests `batch_upsert_requests` cuts them into; what was written.

    What it does NOT verify: edges and stamps — zero is a legitimate answer for both, so a server
    that did not read them looks the same (see `BatchNotAppliedError`). For node rows to MERGE it
    raises `BatchNotAppliedError` on the first request the server answers with zero nodes, before
    anything after it is sent: the edges of nodes that were never written must not follow them,
    and a caller recording the write as done must not record it.

    Sequential by design: a caller that wants concurrency runs several of these (the analysis
    sends node batches four at a time), and edges between one set of nodes must follow them.
    """
    written_nodes = 0
    written_edges = 0
    for planned in _plan(nodes, edges, MAX_REQUEST_BYTES):
        response = await stub.batch_upsert(planned.request)
        if planned.kind == "nodes" and response.upserted_nodes == 0:
            raise BatchNotAppliedError(planned.rows)
        written_nodes += response.upserted_nodes
        written_edges += response.created_edges
    return Written(nodes=written_nodes, edges=written_edges)


def _request(kind: _RequestKind, rows: list[str]) -> BatchUpsertRequest:
    if kind == "edges":
        return BatchUpsertRequest(rows=_document([], rows))
    return BatchUpsertRequest(rows=_document(rows, []))


def _object(raw: object, where: str, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise BatchPayloadError(f"{where} is {type(raw).__name__}, not an object")
    unknown = raw.keys() - allowed
    if unknown:
        raise BatchPayloadError(
            f"{where} carries {sorted(unknown)}, which a batch row does not have "
            f"(it has {sorted(allowed)})",
        )
    return raw


def _text(fields: Mapping[str, Any], key: str, where: str, *, required: bool) -> str:
    value = fields.get(key, "")
    if not isinstance(value, str):
        raise BatchPayloadError(f"{where}: {key} is {type(value).__name__}, not a string")
    if required and not value:
        raise BatchPayloadError(f"{where} has no {key}")
    return value


def _decoded_properties(fields: Mapping[str, Any], where: str) -> dict[str, str]:
    raw = fields.get("properties", {})
    if not isinstance(raw, dict):
        raise BatchPayloadError(f"{where}: properties is {type(raw).__name__}, not an object")
    return _checked_properties(raw, where)


def _node_row(index: int, raw: object) -> NodeRow:
    where = f"node {index}"
    fields = _object(raw, where, _NODE_KEYS)
    absent = fields.get("absent_properties", [])
    if not isinstance(absent, list) or not all(isinstance(name, str) for name in absent):
        raise BatchPayloadError(f"{where}: absent_properties is not a list of names")
    # A JSON boolean and nothing else: "true" or 1 here is a sender that means something the
    # store would have to guess, and guessing "create it" is the defect this flag exists to stop.
    existing_only, create_only = _flag(fields, "existing_only", where), _flag(fields, "create_only", where)
    _one_promise(existing_only, create_only, where)
    return NodeRow(
        fqn=_text(fields, "fqn", where, required=True),
        label=_text(fields, "label", where, required=True),
        project_id=_text(fields, "project_id", where, required=False),
        properties=_decoded_properties(fields, where),
        absent_properties=tuple(absent),
        existing_only=existing_only,
        create_only=create_only,
    )


def _flag(fields: Mapping[str, Any], key: str, where: str) -> bool:
    value = fields.get(key, False)
    if not isinstance(value, bool):
        raise BatchPayloadError(f"{where}: {key} is {type(value).__name__}, not a boolean")
    return value


def _edge_row(index: int, raw: object) -> EdgeRow:
    where = f"edge {index}"
    fields = _object(raw, where, _EDGE_KEYS)
    return EdgeRow(
        source_fqn=_text(fields, "source_fqn", where, required=True),
        target_fqn=_text(fields, "target_fqn", where, required=True),
        edge_type=_text(fields, "edge_type", where, required=True),
        properties=_decoded_properties(fields, where),
    )


def _rows(document: Mapping[str, Any], key: str) -> list[object]:
    raw = document.get(key, [])
    if not isinstance(raw, list):
        raise BatchPayloadError(f"`{key}` is {type(raw).__name__}, not a list")
    return raw


def decode_rows(payload: bytes) -> tuple[list[NodeRow], list[EdgeRow]]:
    """The rows one `BatchUpsertRequest.rows` document carries, or `BatchPayloadError` saying why not."""
    if not payload:
        raise BatchPayloadError(
            "the request carries no rows document; a sender that still fills the retired "
            "`nodes`/`edges` fields predates ADR-190 and writes nothing until it is upgraded",
        )
    try:
        document = json.loads(payload)
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        raise BatchPayloadError(f"the rows are not a JSON document: {exc}") from exc
    fields = _object(document, "the rows document", _DOCUMENT_KEYS)
    nodes = [_node_row(index, raw) for index, raw in enumerate(_rows(fields, "nodes"))]
    edges = [_edge_row(index, raw) for index, raw in enumerate(_rows(fields, "edges"))]
    if not nodes and not edges:
        raise BatchPayloadError("the rows document holds no node and no edge")
    return nodes, edges
