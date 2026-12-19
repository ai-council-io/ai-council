"""Sweep absent nodes and collapse twins only after a complete layer store succeeds (ADR-217)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY
from ai_council_shared.graph_labels import governed_exclusion

from analysis_worker.edge_sweep import _counted, _json_column, _per_kind

logger = logging.getLogger(__name__)

#: Nodes one reconciling statement deletes, at most. A DETACH DELETE takes the node's relationships
#: with it, so a statement's transaction grows with what it deletes; this bounds it however many nodes
#: a run dropped (a stock 3 GB deployment refuses a transaction past 537 MiB — `send_in_batches`).
_DELETE_CHUNK = 2000

#: One project index lookup per chunk for all labels. Return only counts to the worker.
_SWEEP_LAYER_NODES_CYPHER = f"""
    MATCH (n:Entity {{project_id: $pid}})
    WHERE {governed_exclusion('n')}
      AND any(label IN labels(n) WHERE label IN $labels)
      AND $live_stamps[coalesce(n.{LAYER_STORE_PROPERTY}, '')] IS NULL
    WITH n, head([label IN $labels WHERE label IN labels(n)]) AS label
    LIMIT {_DELETE_CHUNK}
    DETACH DELETE n
    WITH label, count(*) AS removed
    RETURN collect([label, removed]) AS removed
"""

#: Of each (label, fqn) of the layer's labels held by more than one node, the node with the most
#: relationships stays (then the lowest id, so a rerun keeps the same one); the rest go with their
#: relationships. One row back: per label, the entities that had twins, the nodes removed, examples.
_COLLAPSE_TWINS_CYPHER = f"""
    MATCH (n:Entity {{project_id: $pid}})
    WHERE {governed_exclusion('n')}
      AND any(label IN labels(n) WHERE label IN $labels)
    WITH head([label IN $labels WHERE label IN labels(n)]) AS label, n.fqn AS fqn, collect(n) AS nodes
    WHERE size(nodes) > 1
    WITH label, fqn, nodes LIMIT {_DELETE_CHUNK}
    UNWIND nodes AS twin
    WITH label, fqn, twin ORDER BY COUNT {{ (twin)--() }} DESC, elementId(twin)
    WITH label, fqn, collect(twin) AS ranked
    UNWIND ranked[1..] AS twin
    DETACH DELETE twin
    WITH label, count(DISTINCT fqn) AS entities, count(*) AS removed, collect(DISTINCT fqn)[..3] AS examples
    RETURN collect([label, entities, removed, examples]) AS twins
"""


async def _sweep_layer_nodes(
    stub: GraphServiceStub, project_id: str, layer_key: str, live_stamps: str, labels: Sequence[str],
) -> None:
    """Reconcile owned labels on the server after all writes succeed (ADR-217).

    Assumes one writer per project. A concurrent unstamped addition would also be removed.
    """
    if not labels:
        return
    removed = await _removed_nodes(stub, project_id, labels, live_stamps)
    await _collapse_twins(stub, project_id, labels)
    logger.info(
        "Layer %s removed %s it did not write again (project %s): %s",
        layer_key, _counted(removed, "node"), project_id, _per_kind(removed),
    )


async def _removed_nodes(
    stub: GraphServiceStub, project_id: str, labels: Sequence[str], live_stamps: str,
) -> Mapping[str, int | None]:
    """Sweep until a statement removes less than it may; what was removed, per label."""
    removed = dict.fromkeys(labels, 0)
    while True:
        reply = await stub.query(QueryRequest(
            cypher=_SWEEP_LAYER_NODES_CYPHER,
            parameters={"pid": project_id, "labels": json.dumps(list(labels)), "live_stamps": live_stamps},
            project_id=project_id,
            write=True,
        ))
        counts = _json_column(reply, "removed")
        if not isinstance(counts, list):
            return dict.fromkeys(labels)
        statement = {str(label): int(count) for label, count in counts}
        for label, count in statement.items():
            removed[label] = removed.get(label, 0) + count
        if sum(statement.values()) < _DELETE_CHUNK:
            return removed


async def _collapse_twins(stub: GraphServiceStub, project_id: str, labels: Sequence[str]) -> None:
    """Prefer the most connected twin. Preventing races requires a uniqueness constraint."""
    while True:
        reply = await stub.query(QueryRequest(
            cypher=_COLLAPSE_TWINS_CYPHER,
            parameters={"pid": project_id, "labels": json.dumps(list(labels))},
            project_id=project_id,
            write=True,
        ))
        twins = _json_column(reply, "twins")
        if not isinstance(twins, list):
            logger.warning("Layer store removed an unknown number of twin nodes for project %s", project_id)
            return
        for label, entities, removed, examples in twins:
            logger.warning(
                "Layer store removed %d twin %s nodes for project %s: %d %s had more than one node, e.g. %s",
                removed, label, project_id, entities, "entity" if entities == 1 else "entities", examples,
            )
        if sum(entities for _label, entities, _removed, _examples in twins) < _DELETE_CHUNK:
            return
