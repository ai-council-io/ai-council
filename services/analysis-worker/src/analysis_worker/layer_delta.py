"""Reuse identical graph rows in a complete hot pass. All files still participate in analysis.
The first pass over legacy stamps refreshes them. A membership change restamps its partition.

Each stamp identifies a partition's members. The values still need to be compared in Neo4j.
The sweep can therefore keep surviving rows without restamping the entire layer on every edit.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import chain
from typing import TypeVar

from ai_council_plugins.context import EdgeData, NodeData
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest
from ai_council_shared.graph_batch import MAX_REQUEST_BYTES, EdgeRow, NodeRow
from ai_council_shared.graph_labels import governed_exclusion
from ai_council_shared.graph_query import query_rows

_REUSE = ContextVar("reuse_unchanged_rows", default=False)
_Row = TypeVar("_Row", NodeRow, EdgeRow)


@contextmanager
def reuse_unchanged_rows() -> Iterator[None]:
    token = _REUSE.set(True)
    try:
        yield
    finally:
        _REUSE.reset(token)


def _key(item: NodeData | EdgeData | NodeRow | EdgeRow) -> tuple[str, ...]:
    if isinstance(item, NodeData | NodeRow):
        return item.label, item.fqn
    return item.source_fqn, item.edge_type, item.target_fqn


def _identity(item: NodeData | EdgeData) -> bytes:
    return hashlib.blake2b(json.dumps(_key(item)).encode(), digest_size=16).digest()


def _bucket(identity: bytes) -> int:
    # 12 bits bound the sweep parameter to 4096 stamps even on multi-million-row layers.
    return int.from_bytes(identity[:2], "big") >> 4


@dataclass(frozen=True)
class LayerStamps:
    layer: str
    labels: Collection[str]
    partitions: dict[int, str] | None = None

    def stamp(self, item: NodeData | EdgeData) -> str:
        if isinstance(item, NodeData) and item.label not in self.labels:
            # Enrichment (e.g. L6 on a Function) must leave its owner's stamp intact.
            return ""
        if self.partitions is None:
            return f"{self.layer}:partial"
        return self.partitions[_bucket(_identity(item))]

    def live_stamps(self) -> str:
        return json.dumps(dict.fromkeys((self.partitions or {}).values(), True))


def layer_stamps(
    layer: str, labels: Collection[str], nodes: Iterable[NodeData], edges: Iterable[EdgeData], *, partial: bool = False,
) -> LayerStamps:
    if not layer or partial:
        return LayerStamps(layer, labels)
    buckets: dict[int, list[bytes]] = defaultdict(list)
    for item in chain((node for node in nodes if node.label in labels), edges):
        identity = _identity(item)
        buckets[_bucket(identity)].append(identity)
    stamps = {
        index: f"{layer}:{hashlib.blake2b(b''.join(sorted(keys)), digest_size=16).hexdigest()}"
        for index, keys in buckets.items()
    }
    return LayerStamps(layer, labels, stamps)


_NODE_MATCH = f"""
    MATCH (n:Entity {{project_id: $pid, fqn: row.fqn}})
    WHERE {governed_exclusion('n')} AND row.label IN labels(n)
      AND all(k IN keys(row.props) WHERE n[k] = row.props[k])
      AND all(k IN row.absent WHERE n[k] IS NULL)
"""
_EDGE_MATCH = f"""
    MATCH (a:Entity {{project_id: $pid, fqn: row.source}})-[r]->(b:Entity {{fqn: row.target}})
    WHERE {governed_exclusion('a')} AND {governed_exclusion('b')}
      AND type(r) = row.kind AND all(k IN keys(row.props) WHERE r[k] = row.props[k])
"""


def _payload(row: NodeRow | EdgeRow) -> dict[str, object]:
    if isinstance(row, NodeRow):
        return {"fqn": row.fqn, "label": row.label, "props": row.properties, "absent": row.absent_properties}
    return {"source": row.source_fqn, "target": row.target_fqn, "kind": row.edge_type, "props": row.properties}


def _documents(rows: list[_Row]) -> Iterator[tuple[list[_Row], str]]:
    """Keep only one comparison document in memory. An oversized row goes straight to upsert."""
    start = 0
    size = 2
    batch: list[str] = []
    for i, row in enumerate(rows):
        text = json.dumps(_payload(row), ensure_ascii=True, separators=(",", ":"))
        if batch and size + len(text) + 1 > MAX_REQUEST_BYTES:
            yield rows[start:i], "[" + ",".join(batch) + "]"
            start, size, batch = i, 2, []
        if len(text) + 2 > MAX_REQUEST_BYTES:
            yield [row], ""
            start = i + 1
            continue
        size += len(text) + int(bool(batch))
        batch.append(text)
    if batch:
        yield rows[start:], "[" + ",".join(batch) + "]"


async def _compare(
    stub: GraphServiceStub, project_id: str, rows: list[_Row], document: str,
) -> list[_Row]:
    """The reply holds at most one batch of indices. An unknown answer keeps all writes."""
    match = _NODE_MATCH if isinstance(rows[0], NodeRow) else _EDGE_MATCH
    reply = await stub.query(QueryRequest(
        cypher=(
            "UNWIND range(0, size($rows) - 1) AS i WITH i, $rows[i] AS row "
            f"WHERE NOT EXISTS {{ {match} }} RETURN collect(i) AS changed"
        ),
        parameters={"pid": project_id, "rows": document},
        project_id=project_id,
    ))
    for result in query_rows(reply):
        changed = result.get("changed")
        if isinstance(changed, list) and all(type(i) is int and 0 <= i < len(rows) for i in changed):
            indices = set(changed)
            return [r for i, r in enumerate(rows) if i in indices]
    return rows


async def changed_rows(
    stub: GraphServiceStub, project_id: str, rows: list[_Row], stamps: LayerStamps,
) -> list[_Row]:
    """Compare only properties the upsert owns, within a single complete hot layer."""
    if not _REUSE.get() or stamps.partitions is None:
        return rows
    # A later row may restore a value changed by an earlier one in the same MERGE.
    if len({_key(row) for row in rows}) != len(rows):
        return rows
    changed: list[_Row] = []
    for batch, document in _documents(rows):
        changed.extend(await _compare(stub, project_id, batch, document) if document else batch)
    return changed
