"""The edge half of a full layer store's reconciliation, and the stamp both halves read (ADR-193).

A layer store writes its rows under one stamp per attempt (`layer_store_stamp`), then sweeps the kinds
its layer owns of the edges that layer wrote under an older stamp (`_sweep_layer_edges`). The node half
and the order of the steps are `analysis_worker.storage._store_graph`'s.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Final

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest, QueryResponse
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY
from ai_council_shared.graph_labels import governed_exclusion
from ai_council_shared.graph_query import query_rows

logger = logging.getLogger(__name__)

#: One edge kind a layer refreshes: its type and the labels of its source node.
EdgeSpec = tuple[str, Sequence[str]]
EdgeSpecs = Sequence[EdgeSpec]

#: Between the writing layer and the attempt's id in a stamp. A layer key never holds it.
_STAMP_SEPARATOR: Final = ":"


def layer_store_stamp(layer_key: str) -> str:
    """The stamp of one layer store attempt: ``<layer>:<uuid4 hex>``, naming the layer that writes.

    The edge sweep reads the writer off it (`_sweep_layer_edges`). A stamp written before it named
    the layer is the bare hex, and the sweep treats it as naming no layer.
    """
    return f"{layer_key}{_STAMP_SEPARATOR}{uuid.uuid4().hex}"


async def _sweep_layer_edges(
    stub: GraphServiceStub, project_id: str, layer_key: str, layer_store: str, specs: Mapping[str, EdgeSpecs],
) -> None:
    """Delete the layer's edges this store did not write: the ones the run no longer emits.

    Runs after every edge of the store is written (`analysis_worker.storage._store_graph`), so an edge
    the run emits again is never absent — a reader in between sees the previous run's edges, then this
    run's, and at worst, for a moment, an edge this run dropped. The kinds and their source labels are
    the layer's own (its entry in *specs*, `analysis_worker.storage.LAYER_EDGE_SPECS`); an edge of the
    same kind from another layer's labels, and a node another writer governs, are not the layer's to
    sweep. Of the edges it may sweep, it takes those whose stamp names this layer as the writer, and
    those whose stamp names no layer (written before the stamp named one, or by a writer that stamps
    nothing) — never another layer's: where two layers write one kind from one label, each sweeps its own.

    What it cannot tell apart: two layers emitting the SAME relationship share one edge, stamped by
    whichever wrote it last. When that layer stops emitting it while the other still does, its sweep
    removes the edge until the other layer's store writes it back, later in the same run.

    It says what it removed in one INFO line per store, per kind, zero included: a sweep allowed to
    stay quiet cannot be told from one that never ran. A count the reply did not carry is said to
    be unknown, never 0.

    What it does NOT do: run for an incremental store — a hook's file set does not own the layer and
    never refreshed its edges — or after a store whose writes failed: the store raises first, and
    the previous run's edges stay rather than a half-written layer losing the rest.
    """
    own = specs.get(layer_key, ())
    if not own:
        # A layer that owns no edge kinds has nothing to sweep, and so nothing to report.
        return
    swept: dict[str, int | None] = {}
    for rel, source_labels in own:
        label_match = " OR ".join(f"a:{lbl}" for lbl in source_labels)
        reply = await stub.query(QueryRequest(
            # `:Entity` is the index key: unlabelled, `a` came from a scan of every `rel` edge (or of
            # every source label) in the store, across all projects.
            cypher=(
                f"MATCH (a:Entity {{project_id: $pid}})-[r:{rel}]->() "
                f"WHERE ({label_match}) AND {governed_exclusion('a')} "
                f"AND coalesce(r.{LAYER_STORE_PROPERTY}, '') <> $layer_store "
                f"AND (r.{LAYER_STORE_PROPERTY} STARTS WITH $writer "
                f"OR NOT coalesce(r.{LAYER_STORE_PROPERTY}, '') CONTAINS $separator) "
                "DELETE r RETURN count(r) AS swept"
            ),
            parameters={"pid": project_id, "layer_store": layer_store,
                        "writer": f"{layer_key}{_STAMP_SEPARATOR}", "separator": _STAMP_SEPARATOR},
            project_id=project_id,
            write=True,
        ))
        count = _count_column(reply, "swept")
        before = swept.get(rel, 0)
        swept[rel] = None if count is None or before is None else before + count
    logger.info(
        "Layer %s swept %s it no longer emits (project %s): %s",
        layer_key, _counted(swept, "edge"), project_id, _per_kind(swept),
    )


def _counted(counts: Mapping[str, int | None], noun: str) -> str:
    """``3 nodes``, ``1 edge`` — or ``an unknown number of nodes`` when a count was not carried."""
    if any(count is None for count in counts.values()):
        return f"an unknown number of {noun}s"
    total = sum(count or 0 for count in counts.values())
    return f"{total} {noun if total == 1 else noun + 's'}"


def _per_kind(counts: Mapping[str, int | None]) -> str:
    """``Class 1, Function 2`` — ``?`` for a count that was not carried."""
    return ", ".join(f"{kind} {'?' if count is None else count}" for kind, count in counts.items())


def _count_column(reply: QueryResponse, column: str) -> int | None:
    """The *column* count of a write's reply, or ``None`` when the reply carried no such row."""
    count = _json_column(reply, column)
    return count if isinstance(count, int) else None


def _json_column(reply: QueryResponse, column: str) -> object:
    """The *column* of a reply's first row, in its own type, or ``None`` when no row carried it.

    The rows arrive as one JSON document (ADR-218): `count(r)` is an int, a `collect(...)` a list.
    """
    for row in query_rows(reply):
        return row.get(column)
    return None
