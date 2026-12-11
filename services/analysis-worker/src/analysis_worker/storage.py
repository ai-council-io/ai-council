"""Per-layer storage: persist and load analysis results via Neo4j and Qdrant.

This module replaces the monolithic Temporal return path. Instead of returning
all nodes/edges through Temporal (which hits gRPC 4MB limit for large projects),
each layer's results are stored immediately after computation.

It also provides the reverse operation: loading a layer's AnalysisResult from
Neo4j so that downstream layers can run independently (e.g. re-running L8
without re-running L1-L7).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final, TypeVar

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    QueryRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsRequest,
    ListPointHashesRequest,
    ListPointHashesResponse,
    UpsertRequest,
    VectorPoint,
    VectorServiceStub,
)
from ai_council_shared.edge_provenance import resolve_provenance
from ai_council_shared.embedding_text import (
    cap_embedding_text,
    embedding_text_hash,
    evidence_to_prose,
    join_embedding_parts,
)
from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY, EdgeRow, NodeRow, upsert_rows
from ai_council_shared.graph_labels import (
    ALL_GROUPING_LABELS,
    PACKAGE_LABELS,
    governed_exclusion,
)
from ai_council_shared.graph_origin import ANALYSIS_ORIGIN, ORIGIN_PROPERTY
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    is_upstream_fault_or_connection_error,
)
from ai_council_shared.point_hashes import point_hashes
from ai_council_shared.resilience import retry_with_backoff
from ai_council_shared.testness import is_test_node
from ai_council_shared.vector_collections import (
    ARCHITECTURE,
    CODE_ELEMENTS,
    QUALITY,
)
from ai_council_shared.vector_point_ids import analysis_point_id
from grpclib import GRPCError
from grpclib.client import Channel
from grpclib.const import Status as GRPCStatus

from analysis_worker.config import settings
from analysis_worker.edge_sweep import (
    _counted,
    _json_column,
    _per_kind,
    _sweep_layer_edges,
    layer_store_stamp,
)
from analysis_worker.serialization import absent_keys, stringify_properties

logger = logging.getLogger(__name__)

BATCH_SIZE = 2000
#: Node batches in flight at once from one layer store. Edges go one batch at a time — concurrent
#: edge MERGEs deadlock in Neo4j when different batches touch the same nodes.
NODE_BATCH_CONCURRENCY = 4
VECTOR_BATCH_SIZE = 200

# Store-retry policy. The default per-call gRPC deadline (shared client) turns a
# half-open connection into a fast DEADLINE_EXCEEDED instead of an infinite hang
# (the failure mode that froze L3 storage for ~1h). We then replay the failed
# store with a FRESH channel — a poisoned (half-open) channel keeps failing
# until rebuilt. All store ops are MERGE-based and idempotent, so replaying a
# batch never duplicates. Connection-class + upstream-fault errors retry;
# client faults (INVALID_ARGUMENT, NOT_FOUND, …) propagate immediately.
_STORE_MAX_ATTEMPTS = 3
_STORE_RETRY_BACKOFF_S: tuple[float, ...] = (1.0, 3.0)

_StoreT = TypeVar("_StoreT")
_ItemT = TypeVar("_ItemT")


async def _with_store_retry(
    attempt: Callable[[], Awaitable[_StoreT]],
    *,
    what: str,
) -> _StoreT:
    """Run an idempotent store ``attempt``, retrying transient gRPC failures.

    ``attempt`` MUST create (and close) its own stub/channel each call so a
    half-open channel is dropped between tries rather than reused.
    """
    for n in range(1, _STORE_MAX_ATTEMPTS + 1):
        try:
            return await attempt()
        except Exception as exc:  # noqa: BLE001 — re-raised below unless transient
            if n >= _STORE_MAX_ATTEMPTS or not is_upstream_fault_or_connection_error(exc):
                raise
            backoff = _STORE_RETRY_BACKOFF_S[n - 1]
            logger.warning(
                "store %s: transient gRPC failure (attempt %d/%d) — replaying "
                "on a fresh channel in %.0fs: %s",
                what, n, _STORE_MAX_ATTEMPTS, backoff, exc,
            )
            await asyncio.sleep(backoff)
    raise AssertionError("unreachable")  # pragma: no cover


#: Below this a batch is not worth splitting further: the per-transaction
#: overhead starts to dominate, and a store that cannot fit 100 rows is telling
#: us about the deployment, not about the batch.
MIN_BATCH_SIZE = 100


def _is_transaction_too_large(exc: BaseException) -> bool:
    """True when Neo4j refused the transaction for want of memory.

    graph-service maps ``Neo.TransientError.General.MemoryPoolOutOfMemoryError``
    to ``RESOURCE_EXHAUSTED`` precisely so this is answerable here. It is the one
    transient failure that replaying unchanged cannot fix: the ceiling
    (``db.memory.transaction.total.max``) does not move between attempts, so the
    same batch is refused at the same size, every time.
    """
    return isinstance(exc, GRPCError) and exc.status is GRPCStatus.RESOURCE_EXHAUSTED


async def send_in_batches(
    items: Sequence[_ItemT],
    send: Callable[[Sequence[_ItemT]], Awaitable[None]],
    *,
    what: str,
    size: int = BATCH_SIZE,
    concurrency: int = 1,
) -> None:
    """Push ``items`` through ``send`` in transactions the store can hold.

    Every graph write in this worker is a series of MERGE batches, and each
    batch is one Neo4j transaction. On a large repository those transactions can
    exceed ``db.memory.transaction.total.max`` — 537 MiB on a stock 3 GB
    deployment, which a 11.7k-file project reached on 2026-07-27. The failure is
    deterministic at a given size, so the answer is to send less, not to try
    again: this halves the batch (and stops sending them concurrently, since
    concurrent transactions share the same pool) and replays the slice that
    failed. MERGE is idempotent, so replaying costs nothing but time.

    Any other failure propagates — transport blips are the caller's business
    (``_with_store_retry``), and a client fault must not be quietly re-attempted
    in ever smaller pieces.
    """
    if not items:
        return
    start = 0
    batch = size
    lanes = max(concurrency, 1)
    while start < len(items):
        window = items[start : start + batch * lanes]
        slices = [window[i : i + batch] for i in range(0, len(window), batch)]
        try:
            if lanes == 1:
                for chunk in slices:
                    await send(chunk)
            else:
                await asyncio.gather(*(send(chunk) for chunk in slices))
        except Exception as exc:
            if not _is_transaction_too_large(exc) or batch <= MIN_BATCH_SIZE:
                raise
            lanes = 1
            batch = max(batch // 2, MIN_BATCH_SIZE)
            logger.warning(
                "store %s: Neo4j refused the transaction for want of memory — "
                "retrying this slice at batch=%d, concurrency=1: %s",
                what, batch, exc,
            )
            continue
        start += len(window)


# Layers that produce exclusive node labels — old nodes must be cleaned before re-storing.
# Without cleanup, re-analysis leaves stale nodes from previous runs.
LAYER_CLEANUP_LABELS: dict[str, list[str]] = {
    "L0_stack": ["Technology"],
    "L0_filesystem": ["File", "Directory"],
    "L1_structure": list(ALL_GROUPING_LABELS),
    "L3_metrics": ["Class", "Function", "Endpoint"],
    "L4_architecture": ["ArchGroup"],
    "L5_patterns": ["DetectedPattern"],
    "data_layer": ["Table", "Column", "DataSource"],
    "L7_ddd": ["BoundedContext", "Aggregate", "DomainEvent"],
    "L8_smells": ["ArchSmell", "CodeSmell"],
    "L9_quality": ["QualityAssessment", "FitnessFunction"],
}

VECTORIZABLE_LABELS = {
    *ALL_GROUPING_LABELS,
    "Class",
    "Function",
    "Endpoint",
    "ArchGroup",
    "DetectedPattern",
    "ArchSmell",
    "CodeSmell",
    "BoundedContext",
    "Aggregate",
    "QualityAssessment",
    "FitnessFunction",
    "Finding",
}

LABEL_TO_COLLECTION: dict[str, str] = {
    **{lbl: CODE_ELEMENTS for lbl in ALL_GROUPING_LABELS},
    "Class": CODE_ELEMENTS,
    "Function": CODE_ELEMENTS,
    "Endpoint": ARCHITECTURE,
    "ArchGroup": ARCHITECTURE,
    "DetectedPattern": ARCHITECTURE,
    "ArchSmell": QUALITY,
    "CodeSmell": QUALITY,
    "BoundedContext": ARCHITECTURE,
    "Aggregate": ARCHITECTURE,
    "QualityAssessment": QUALITY,
    "FitnessFunction": QUALITY,
    "Finding": QUALITY,  # external findings (source-first, ADR-040)
}

# Labels the post-pipeline merged-graph pass (``vectorize_project_from_graph``)
# vectorizes. ``Finding`` is EXCLUDED on purpose: external findings are owned by
# the per-source ingestion path (``store_external_findings``), which carries the
# ``source`` payload the merged-graph scan doesn't select and prunes per-source.
# Letting the whole-project pass also touch them would drop that payload on
# re-embed and let one analysis prune another source's finding vectors.
GRAPH_VECTORIZED_LABELS = VECTORIZABLE_LABELS - {"Finding"}

#: What the whole-project pass prunes, per collection: every label it vectorizes there. Its
#: ``nodes`` are the COMPLETE set of these labels, so a point of one of them that no node names any
#: more is stale — a label with no node left, in a collection the run wrote nothing to, included
#: (ADR-191: pruning only the labels a run carried kept a vanished label's points forever).
GRAPH_OWNED_LABELS: dict[str, frozenset[str]] = {
    collection: frozenset(
        label for label in GRAPH_VECTORIZED_LABELS if LABEL_TO_COLLECTION[label] == collection
    )
    for collection in {LABEL_TO_COLLECTION[label] for label in GRAPH_VECTORIZED_LABELS}
}


@dataclass
class StorageStats:
    """Statistics from storing a single layer's results.

    `store_error` is the third state, and it is what separates "this layer produced nothing"
    from "this layer was not allowed to store what it produced". Both used to leave every count
    at zero, so a graph-service refusal — a READ-mode transaction, a full disk, an unreachable
    Neo4j — was reported exactly as an empty layer and the job finished with an empty
    `error_message` (AF-384).

    It carries the CAUSE rather than a flag: whoever reads it is looking at an analysis page and
    cannot open a container log, so a bool would only move the silence one hop.
    """

    nodes_stored: int = 0
    edges_stored: int = 0
    vectors_stored: int = 0
    store_error: str = ""


_ALWAYS_STRING_KEYS = frozenset({
    "name", "file_path", "signature", "fqn", "layer",
    "description", "language", "pattern_type", "smell_type",
    "style", "evidence", "status", "metadata_json",
})

#: Keys the store writes onto a node for itself. A layer read back keeps none of them: the stamp of
#: the store that wrote a node is not a property of what the layer found.
_STORAGE_ONLY_KEYS = frozenset({"project_id", LAYER_STORE_PROPERTY})


def _parse_stored_properties(props: dict[str, str]) -> dict[str, Any]:
    """Reverse stringify_properties: convert string values back to native types.

    Rules:
    - ``_STORAGE_ONLY_KEYS`` are skipped (the writer stamps them; no NodeData carried them).
    - Keys in ``_ALWAYS_STRING_KEYS`` are kept as strings (never coerced).
    - ``"true"``/``"false"`` → bool.
    - Strings starting with ``[``, ``{``, or ``"`` → attempt ``json.loads``.
    - Otherwise try int, then float, then keep as string.
    """
    result: dict[str, Any] = {}
    for key, value in props.items():
        if key in _STORAGE_ONLY_KEYS:
            continue
        if not isinstance(value, str):
            result[key] = value
            continue
        if key in _ALWAYS_STRING_KEYS:
            result[key] = value
            continue
        if value in ("true", "false"):
            result[key] = value == "true"
        elif value and value[0] in ("[", "{", '"'):
            try:
                result[key] = json.loads(value)
            except (json.JSONDecodeError, ValueError):
                result[key] = value
        else:
            try:
                result[key] = int(value)
            except ValueError:
                try:
                    result[key] = float(value)
                except ValueError:
                    result[key] = value
    return result


def node_row(node: NodeData, project_id: str, *, layer_store: str = "") -> NodeRow:
    """The row one analysis node travels as to graph-service (`ai_council_shared.graph_batch`).

    Marks test-source nodes with ``is_test`` (M6): a single write-time
    choke point so read queries can exclude test fixtures reliably —
    including namespace-based entities (C#/C++/PHP) whose FQNs carry no
    path information but whose ``file_path`` does.

    The same choke point stamps the analysis mark (ADR-180): a project clear deletes a node
    only when it says the analysis wrote it, and this is the one place every analysis node
    is built (``test_every_node_the_analysis_writes_is_marked.py`` holds that). Stamped after
    the plugin's properties, like ``project_id``, so no plugin decides what a clear may take.

    ``layer_store`` is the stamp of the layer store writing the node (`_store_graph`), the one its
    edges carry: the store removes the layer's nodes without it once the layer is written.
    """
    props = stringify_properties(node.properties)
    props["project_id"] = project_id
    props[ORIGIN_PROPERTY] = ANALYSIS_ORIGIN
    if layer_store:
        props[LAYER_STORE_PROPERTY] = layer_store
    if "is_test" not in props and is_test_node(node.fqn, node.properties):
        props["is_test"] = "true"
    return NodeRow(
        fqn=node.fqn,
        label=node.label,
        project_id=project_id,
        properties=props,
        # What the producer says the node does NOT have: the store removes each key, so a value
        # an earlier analysis stored cannot outlive the moment it stopped being true. The writer
        # stamps the identity keys itself, and no plugin's `None` may unset them.
        absent_properties=tuple(
            key for key in absent_keys(node.properties) if key not in _IDENTITY_KEYS
        ),
    )


#: Keys the writer owns. A plugin's `None` under one of them is not a statement about the node.
_IDENTITY_KEYS = frozenset({"fqn", "project_id", ORIGIN_PROPERTY, LAYER_STORE_PROPERTY})


def edge_row(edge: EdgeData, *, layer_store: str = "") -> EdgeRow:
    """The row one analysis edge travels as to graph-service (`ai_council_shared.graph_batch`).

    Stamps every edge with a discrete ``provenance`` tag (EXTRACTED / INFERRED /
    AMBIGUOUS) at this single write-time choke point — so plugins never have to
    set it and the tag is applied uniformly across all edge types. A plugin may
    still override by putting ``provenance`` in the edge properties.

    ``layer_store`` is the stamp of the layer store writing the edge (`_store_graph`): the store
    sweeps its layer's edge kinds of every edge without it once all of its own are written.
    """
    props = dict(edge.properties)
    props["provenance"] = resolve_provenance(edge.edge_type, edge.properties)
    if layer_store:
        props[LAYER_STORE_PROPERTY] = layer_store
    return EdgeRow(
        source_fqn=edge.source_fqn,
        target_fqn=edge.target_fqn,
        edge_type=edge.edge_type,
        properties=stringify_properties(props),
    )


#: Properties that say what a node IS, in descending discriminative order. Read against the
#: keys writers actually write — `knowledge/note/1149a495468347efa78da9a106d06e8a` and the plugins — rather than from
#: memory: this list carried ``pattern_type`` for as long as it existed, and NOTHING has ever
#: written that key. `:DetectedPattern` writes ``type`` (schema line 504), so the only property
#: this function picked up from a pattern node was ``evidence``, and its whole embedded text
#: was that property's JSON dump. Measured live: the question "rank fusion evidence_answer
#: retrieval" came back as five `DetectedPattern` rows, matched on the literal word "evidence".
#:
#: `tests/unit/test_analysis_worker/test_embedding_text_contract.py` runs the reference
#: analysis and holds this list to what the writers produce, so the next such mismatch fails a
#: test instead of quietly degrading every vector of one label.
_DISCRIMINATIVE_PROPERTIES: tuple[str, ...] = (
    "name", "signature", "description",
    "style", "type", "smell_type",
    "attribute", "sub_attribute", "status", "evidence",
    # External findings (:Finding) — the human-readable message and
    # the rule id carry the semantic signal for similarity search.
    "message", "rule_id",
)

#: Properties whose stored form is a JSON string and which are therefore reshaped into prose
#: before they reach the embedder (see `ai_council_shared.embedding_text`).
_JSON_PROPERTIES: frozenset[str] = frozenset({"evidence"})

#: The one locator `node_to_text` emits from properties rather than from the node itself. Named
#: so the scan's projection can be derived from the producer's key list instead of repeating it.
_FILE_PATH_PROPERTY: Final = "file_path"


def node_to_text(node: NodeData) -> str:
    """Generate text for embedding from node properties.

    Field order is deliberate: the most semantically discriminative fields
    (name, signature, description, …) come FIRST, and the long-but-low-signal
    ``fqn``/``file_path`` come LAST. The embedder truncates the text to
    ``EMBEDDING_MAX_CHARS`` (attention is O(seq²); a long text makes the whole
    batch tens of times slower — see ``Embedder``), so front-loading the meaning
    means the cap keeps what matters for "find entities by purpose" search.

    That rule is now written down and enforced rather than restated here — see
    `ai_council_shared.embedding_text`, which also carries what it cost while it
    was only a docstring.
    """
    parts: list[str] = []
    for key in _DISCRIMINATIVE_PROPERTIES:
        value = node.properties.get(key)
        if not value:
            continue
        # A serialized structure is not prose: its key names and punctuation are the loudest
        # tokens in it and they describe the SERIALIZATION, not the node.
        rendered = evidence_to_prose(value) if key in _JSON_PROPERTIES else str(value)
        if rendered:
            parts.append(f"{key}: {rendered}")
    # Lower-signal locators last (file_path, then label+fqn): useful for
    # disambiguation but long, so they're the first thing dropped on truncation.
    file_path = node.properties.get(_FILE_PATH_PROPERTY)
    if file_path:
        parts.append(f"file_path: {file_path}")
    parts.append(f"{node.label}: {node.fqn}")
    return join_embedding_parts(*parts)


def _create_vector_stub() -> tuple[VectorServiceStub, Channel]:
    """Create a vector-service gRPC stub and its channel.

    Returns:
        Tuple of (stub, channel). Caller must close channel when done.
    """
    return create_stub(VectorServiceStub, settings.vector_service_host)


async def _delete_vectors_for_fqns(
    fqns_with_labels: list[tuple[str, str]],
) -> None:
    """Delete Qdrant vectors for the given (fqn, label) pairs.

    Groups point IDs by collection and deletes them `_DELETE_POINTS_CHUNK` a
    request (`_delete_points`). Failures are logged but never raised — vector
    cleanup must not block Neo4j operations.

    Args:
        fqns_with_labels: List of (fqn, label) tuples. Labels not in
            LABEL_TO_COLLECTION are silently skipped.
    """
    if not fqns_with_labels:
        return

    # Group point IDs by collection
    collections: dict[str, list[str]] = {}
    for fqn, label in fqns_with_labels:
        collection = LABEL_TO_COLLECTION.get(label)
        if not collection:
            continue
        point_id = analysis_point_id(fqn, label)
        collections.setdefault(collection, []).append(point_id)

    if not collections:
        return

    stub, channel = _create_vector_stub()
    try:
        for collection_name, point_ids in collections.items():
            deleted = await _delete_points(stub, collection_name, point_ids)
            logger.info("Deleted %d of %d vectors from '%s'", deleted, len(point_ids), collection_name)
    finally:
        await close_channel_safely(channel)


async def _delete_points(stub: VectorServiceStub, collection_name: str, point_ids: list[str]) -> int:
    """Delete *point_ids*, `_DELETE_POINTS_CHUNK` a request; the ids whose request was answered.

    Best-effort: a failed request is logged with its cause and the rest still go — vector cleanup must
    not block the graph's.
    """
    deleted = 0
    for start in range(0, len(point_ids), _DELETE_POINTS_CHUNK):
        chunk = point_ids[start : start + _DELETE_POINTS_CHUNK]
        try:
            await stub.delete_points(DeletePointsRequest(collection_name=collection_name, point_ids=chunk))
        except Exception:
            logger.warning(
                "Failed to delete %d of %d vectors from '%s'",
                len(chunk), len(point_ids), collection_name, exc_info=True,
            )
        else:
            deleted += len(chunk)
    return deleted


#: The relationships L3 writes. Its store refreshes them among surviving nodes and a resumed run loads
#: them back — one list for both, so a relationship added to L3 cannot reach one and miss the other.
#: Held against what the L3 plugins actually write by
#: `tests/unit/test_analysis_worker/test_every_edge_l3_writes_is_refreshed.py`.
#: Not here: `CONTAINS` from a C++ namespace, which L3 also writes and sweeps (`LAYER_EDGE_SPECS`). A
#: resumed run loads edges by kind alone, so loading it back would hand L3 every `CONTAINS` of the project.
L3_EDGE_TYPES: tuple[str, ...] = (
    "DEFINES", "HAS_METHOD", "INHERITS", "IMPLEMENTS", "USES_TRAIT", "USES_TYPE",
    "CALLS", "EXPOSES", "CALLS_EXTERNAL", "ROUTES_TO",
)

#: Per layer, the edge kinds a full store of it refreshes: the edge type plus the labels of its SOURCE
#: node. A layer sweeps them among the edges IT wrote (`_sweep_layer_edges` reads the writer off the
#: stamp), so two layers may name one kind from one source label: L0 and L1 both write `CONTAINS` from
#: `Directory` (a C package is its directory), L1 and L3 both write it from `CppNamespace` (L3's C++
#: plugin puts a class under its namespace).
LAYER_EDGE_SPECS: dict[str, list[tuple[str, list[str]]]] = {
    "L0_filesystem": [("CONTAINS", ["Directory"])],
    "L1_structure": [
        ("CONTAINS", [*ALL_GROUPING_LABELS, "Directory"]),
        ("MAPPED_TO", list(ALL_GROUPING_LABELS)),
    ],
    "L2_dependencies": [
        ("IMPORTS", list(ALL_GROUPING_LABELS)),
        ("DEPENDS_ON", [*ALL_GROUPING_LABELS, "Directory"]),
    ],
    "L3_metrics": [
        *((rel, ["Class", "Function", "Endpoint", "File", *ALL_GROUPING_LABELS]) for rel in L3_EDGE_TYPES),
        ("CONTAINS", ["CppNamespace"]),
    ],
    "L4_architecture": [
        ("BELONGS_TO", [*ALL_GROUPING_LABELS, "Directory"]),
        ("ALLOWED_DEPENDENCY", ["ArchGroup"]),
        ("VIOLATES_DEPENDENCY", ["ArchGroup", *ALL_GROUPING_LABELS, "Directory"]),
    ],
    "data_layer": [
        ("CONTAINS", ["DataSource"]), ("HAS_COLUMN", ["Table"]), ("REFERENCES", ["Table"]), ("MAPS_TO", ["Class"]),
    ],
    "L5_patterns": [("IMPLEMENTS_PATTERN", ["Class"])],
    "L7_ddd": [
        (rel, ["BoundedContext", "Aggregate", "DomainEvent"])
        for rel in ("CONTAINS", "HAS_ENTITY", "HAS_ROOT", "CONTEXT_MAP", "PUBLISHED_BY")
    ] + [("BELONGS_TO", ["BoundedContext", "Aggregate"])],
    "L8_smells": [("DETECTED_IN", ["ArchSmell", "CodeSmell"])],
    "git_coupling": [("COUPLED_WITH", ["File"])],
}

#: Nodes one reconciling statement deletes, at most. A DETACH DELETE takes the node's relationships
#: with it, so a statement's transaction grows with what it deletes; this bounds it however many nodes
#: a run dropped (a stock 3 GB deployment refuses a transaction past 537 MiB — `send_in_batches`).
_DELETE_CHUNK = 2000

#: The nodes of a layer's labels that this store did not write: those without its stamp. ONE statement
#: for all the layer's labels (`$labels`) — each statement reads the project's nodes through
#: `Entity(project_id)`, and L1 alone owns some twenty labels. A node counts under the first of the
#: layer's labels it carries, and the reply is one row whatever the graph holds: the read this
#: replaced answered with a row per stored node (ADR-217). `:Entity` lets the planner seek the
#: project and narrows nothing, so the lookup states which governed labels it will not reach (AF-240).
_SWEEP_LAYER_NODES_CYPHER = f"""
    MATCH (n:Entity {{project_id: $pid}})
    WHERE {governed_exclusion('n')}
      AND any(label IN labels(n) WHERE label IN $labels)
      AND coalesce(n.{LAYER_STORE_PROPERTY}, '') <> $layer_store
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


async def _clear_layer_metadata(stub: GraphServiceStub, project_id: str, layer_key: str) -> None:
    """Delete the layer's metadata node before the layer is written again.

    `store_layer_results` writes the new one only once the layer is stored, so a store that fails
    leaves the layer unstamped and a retry runs it again.
    """
    await stub.query(QueryRequest(
        cypher="MATCH (n:LayerMetadata {project_id: $pid, layer: $layer}) DETACH DELETE n",
        parameters={"pid": project_id, "layer": layer_key},
        project_id=project_id,
        write=True,
    ))


async def _sweep_layer_nodes(
    stub: GraphServiceStub, project_id: str, layer_key: str, layer_store: str,
) -> None:
    """Delete the layer's nodes this store did not write, then collapse twins of the ones it did.

    What it does not do: read the layer back. The diff it replaced read the fqn of every node of each
    label the layer owns into the worker and compared them there — keycloak's `Function` alone was
    80 040 rows in one 11.4 MB reply, decoded by betterproto inside the worker's event loop (7.5 s;
    a 27.7 s `/metrics` gap with three layer processes on two cores), after a read that scanned the
    `Function` index of every project in Neo4j (~42 s). graph-service compares the stamp, and every
    reply is a count (ADR-217). Nor does it run for an incremental store — a hook's file set does not
    own the layer — or after a store whose writes failed: the previous run's nodes stay rather than a
    half-written layer losing the rest.

    What it cannot tell apart: a node another writer put under one of the layer's labels while the
    store ran — the edit hook's reanalysis of a file — carries no stamp and goes; the next edit of that
    file writes it again. The diff before it had the same window, between its read and its deletes.

    Runs after every row of the store is written (`_store_graph`) and before the layer's edges are
    swept, so they are swept among the nodes that stay: a node the run writes again is never absent,
    one it no longer writes goes at the end. A node of the layer's label whose fqn the run wrote under
    another label goes too — the old diff compared fqns across labels and kept it. It says what it
    removed in one INFO line, per label, zero included; a count the reply did not carry is unknown.
    """
    labels = LAYER_CLEANUP_LABELS.get(layer_key)
    if not labels:
        return
    removed = await _removed_nodes(stub, project_id, labels, layer_store)
    await _collapse_twins(stub, project_id, labels)
    logger.info(
        "Layer %s removed %s it did not write again (project %s): %s",
        layer_key, _counted(removed, "node"), project_id, _per_kind(removed),
    )


async def _removed_nodes(
    stub: GraphServiceStub, project_id: str, labels: Sequence[str], layer_store: str,
) -> Mapping[str, int | None]:
    """Sweep until a statement removes less than it may; what was removed, per label."""
    removed = dict.fromkeys(labels, 0)
    while True:
        reply = await stub.query(QueryRequest(
            cypher=_SWEEP_LAYER_NODES_CYPHER,
            parameters={"pid": project_id, "labels": json.dumps(list(labels)), "layer_store": layer_store},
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
    """Leave one node per (label, fqn) of the layer's labels, and say how many twins went, if any did.

    A twin is a second node of one (label, fqn). The graph has no uniqueness constraint, and a MERGE
    is race-free only under one: two writes of one entity in concurrent transactions — two node
    batches of a store (`NODE_BATCH_CONCURRENCY`) carrying one entity twice, which every layer did
    before ADR-197 — each create a node. Every later MERGE then matches all of them and keeps them
    alive. Measured 2026-10-06: huge-crm 251 column fqns in 773 nodes, northwind-dwh one directory in two.

    Twins are written by the same statements, so they carry the same properties and the same
    relationships (measured on all 252 twinned fqns of the stand: equal in- and out-degree); the one
    with the most relationships stays all the same.

    What it does not do: prevent a twin. A store writes one row per entity now, but two independent
    writers of one entity (the edit hook's reanalysis during a full run) can still race; the next full
    store of the layer collapses what they made. Twins of a fqn the run no longer writes went with the
    sweep before this, and a node whose LABEL changed between runs is not a twin: the sweep took it.
    """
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


async def _cleanup_affected_nodes(
    stub: GraphServiceStub,
    project_id: str,
    layer_key: str,
    affected_fqns: set[str],
) -> None:
    """Delete layer-specific nodes only for affected entities.

    Used during incremental re-analysis instead of full-label cleanup.
    Only removes nodes that are linked to entities in the affected scope.
    """
    if not affected_fqns:
        return

    fqn_list = json.dumps(list(affected_fqns))

    # NOTE: vectors are NOT pruned here. The post-pipeline merged-graph pass
    # (``vectorize_project_from_graph``, full_sync) is the single authority for
    # native-entity vector lifecycle — it re-embeds changed nodes and prunes any
    # whose graph node is gone (incl. patterns/smells deleted just below). So
    # this cleanup only has to keep the GRAPH consistent.
    if layer_key == "L5_patterns":
        # Delete DetectedPattern nodes where any participant is in the affected set
        await stub.query(QueryRequest(
            cypher=_AFFECTED_PATTERNS_CLEANUP_CYPHER,
            parameters={"pid": project_id, "fqns": fqn_list},
            project_id=project_id,
            write=True,
        ))
        logger.info(
            "Cleaned affected DetectedPattern nodes for %d entities (project %s)",
            len(affected_fqns), project_id,
        )

    elif layer_key == "L8_smells":
        # Delete smell nodes whose DETECTED_IN target is in the affected set
        await stub.query(QueryRequest(
            cypher=_AFFECTED_SMELLS_CLEANUP_CYPHER,
            parameters={"pid": project_id, "fqns": fqn_list},
            project_id=project_id,
            write=True,
        ))
        logger.info(
            "Cleaned affected smell nodes for %d entities (project %s)",
            len(affected_fqns), project_id,
        )

    # Do NOT delete the LayerMetadata node during incremental —
    # it will be updated via MERGE in store_layer_results.


#: The incremental cleanup above finds the affected entities by fqn. `:Entity` on that end is what
#: lets the planner seek them: unlabelled, it read every pattern or smell edge in the store and
#: filtered (tests/integration/test_no_lookup_by_fqn_scans_the_graph_neo4j.py). Every node carries
#: `:Entity`, so the label narrows nothing — and a lookup through `:Entity` must say which governed
#: labels it will not reach, or the Query RPC refuses it (AF-240).
_AFFECTED_PATTERNS_CLEANUP_CYPHER = (
    "MATCH (c:Entity)-[:IMPLEMENTS_PATTERN]->(p:DetectedPattern {project_id: $pid}) "
    f"WHERE c.fqn IN $fqns AND {governed_exclusion('c')} "
    "WITH DISTINCT p DETACH DELETE p"
)
_AFFECTED_SMELLS_CLEANUP_CYPHER = (
    "MATCH (s)-[:DETECTED_IN]->(t:Entity {project_id: $pid}) "
    f"WHERE t.fqn IN $fqns AND (s:ArchSmell OR s:CodeSmell) AND {governed_exclusion('t')} "
    "WITH DISTINCT s DETACH DELETE s"
)


async def _store_graph(
    project_id: str,
    nodes: list[NodeData],
    edges: list[EdgeData],
    layer_key: str = "",
    incremental_cleanup_fqns: set[str] | None = None,
) -> tuple[int, int]:
    """Store nodes and edges in Neo4j via graph-service.

    Uses concurrent batch operations (up to MAX_CONCURRENT) to maximize
    throughput while avoiding Neo4j write contention.

    Wrapped in ``_with_store_retry``: every attempt opens a fresh channel, so a
    transient transport failure (half-open HTTP/2, peer restart) is replayed on
    a clean connection rather than hanging or bubbling a whole-pipeline retry.
    All upserts are MERGE-based, so the replay is duplicate-safe. Batch sizing
    is ``send_in_batches``'s business: a transaction Neo4j refuses for want of
    memory is re-sent smaller rather than re-sent identical.
    """
    if not nodes and not edges:
        return 0, 0

    async def _attempt() -> tuple[int, int]:
        stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
        # One stamp per attempt: a replayed attempt writes every row again under its own, so the
        # sweeps after it keep exactly what the attempt that finished wrote.
        layer_store = layer_store_stamp(layer_key)
        try:
            if incremental_cleanup_fqns is not None:
                await _cleanup_affected_nodes(
                    stub, project_id, layer_key, incremental_cleanup_fqns,
                )
            else:
                await _clear_layer_metadata(stub, project_id, layer_key)

            async def _send_nodes(chunk: Sequence[NodeData]) -> None:
                await upsert_rows(stub, nodes=[node_row(n, project_id, layer_store=layer_store) for n in chunk])

            async def _send_edges(chunk: Sequence[EdgeData]) -> None:
                await upsert_rows(stub, edges=[edge_row(e, layer_store=layer_store) for e in chunk])

            await send_in_batches(
                nodes, _send_nodes,
                what=f"nodes({layer_key or 'layer'})", concurrency=NODE_BATCH_CONCURRENCY,
            )
            # Edges go one batch at a time — concurrent edge MERGEs deadlock in
            # Neo4j when different batches touch the same nodes.
            await send_in_batches(edges, _send_edges, what=f"edges({layer_key or 'layer'})")
            # Only now: every row the run emits again carries this store's stamp, so the sweeps remove
            # nothing a reader still needs (`_sweep_layer_nodes`, then `_sweep_layer_edges`).
            if incremental_cleanup_fqns is None:
                await _sweep_layer_nodes(stub, project_id, layer_key, layer_store)
                await _sweep_layer_edges(stub, project_id, layer_key, layer_store, LAYER_EDGE_SPECS)

            return len(nodes), len(edges)
        finally:
            await close_channel_safely(channel)

    return await _with_store_retry(_attempt, what=f"graph({layer_key or 'layer'})")


#: Stable content hash of the embed text — used to skip re-embedding unchanged nodes on
#: re-analysis (embedding is the pipeline's slowest step). Shared with the knowledge index,
#: which gained the same mechanism in AF-143: a second implementation of a hash drifts, and a
#: drifted hash reads as "everything is stale" forever.
_embed_text_hash = embedding_text_hash


def _is_transient_transport_error(exc: BaseException) -> bool:
    """Retry predicate for paginated bulk reads (graph pages, hash pages).

    grpclib surfaces a connection dropped mid-response as a bare
    ``AssertionError`` (protocol.py: "Received less data than expected"),
    which no gRPC-status classifier catches — include it explicitly on top
    of the shared transport/upstream predicate.
    """
    if isinstance(exc, AssertionError):
        return True
    return is_upstream_fault_or_connection_error(exc)


# ``ListPointHashes`` page size: 10k {uuid, sha256} pairs ≈ 1 MB on the wire, one JSON document that
# decodes in ~4 ms (ADR-219). The whole-project unary response this replaces would hit gRPC transport
# limits at ~500k+ points — the same truncation class as the vectorize read.
_HASH_PAGE_SIZE = 10_000

#: Nodes or points the vector pass handles between two turns of the worker's event loop (ADR-219). The
#: work per node — its embed text and that text's hash — is tens of microseconds, so a turn of 2 000
#: holds the loop for tens of milliseconds; one pass over keycloak's 112 379 nodes in a single turn held it
#: 4.1 s (L3 alone, on an idle host, 2026-10-23).
_VECTOR_TURN = 2_000

#: Point ids one `DeletePoints` request carries: a project's stale points in a single request made a
#: request whose size grew with the project.
_DELETE_POINTS_CHUNK = 2_000

#: Upserts in flight at once — overlaps Qdrant writes with the embedder's work on the previous batch.
_UPSERTS_IN_FLIGHT = 3


@retry_with_backoff(
    max_attempts=3,
    min_wait=1.0,
    max_wait=10.0,
    retry_if=_is_transient_transport_error,
)
async def _fetch_hash_page(
    collection_name: str, project_id: str, labels: list[str], offset: str,
) -> ListPointHashesResponse:
    """One page of existing point hashes — fresh channel per attempt.

    A truncated response poisons the HTTP/2 connection, so a retry must
    never reuse it (and never share the ``_store_vectors`` upsert channel).
    """
    stub, channel = create_stub(VectorServiceStub, settings.vector_service_host)
    try:
        return await stub.list_point_hashes(ListPointHashesRequest(
            collection_name=collection_name,
            project_id=project_id,
            labels=labels,
            page_size=_HASH_PAGE_SIZE,
            page_offset=offset,
        ))
    finally:
        await close_channel_safely(channel)


async def _list_existing_hashes(
    collection_name: str, project_id: str, labels: list[str],
) -> dict[str, tuple[str, str]]:
    """Every stored point of the project's *labels*, by normalised id: ``(id as stored, content hash)``.

    Qdrant canonicalises a 32-hex id into a dashed UUID, so the stored id (``0000598b-c340-…``) differs
    from `analysis_point_id` (``0000598bc340…``): points are matched dash-stripped and deleted by the id
    as stored. Each page is one document (`ai_council_shared.point_hashes`, ADR-219), decoded inside the
    handling of its call.

    Degrades to PARTIAL on a mid-pagination failure (after per-page retries) — a page that cannot be
    read included — instead of raising: a partial map is strictly safe — unseen points are treated as
    changed (re-embedded, idempotent) and never appear among prune candidates (a point can only be
    pruned if it was LISTED and is absent from the current run).
    """
    out: dict[str, tuple[str, str]] = {}
    offset = ""
    while True:
        try:
            resp = await _fetch_hash_page(collection_name, project_id, labels, offset)
            page = point_hashes(resp)
        except Exception as exc:  # noqa: BLE001 — degrade to partial listing
            logger.warning(
                "list_point_hashes page failed for '%s' after retries "
                "(%d hash(es) collected so far) — continuing with a partial "
                "map (unseen points re-embed, none of them get pruned): %s",
                collection_name, len(out), exc,
            )
            break
        out.update({point_id.replace("-", ""): (point_id, h) for point_id, h in page.items()})
        if not resp.next_page_offset:
            break
        offset = resp.next_page_offset
    return out


async def _in_turns(items: Iterable[_ItemT]) -> AsyncIterator[_ItemT]:
    """*items*, giving the event loop a turn after every `_VECTOR_TURN` of them (ADR-219)."""
    for count, item in enumerate(items, 1):
        yield item
        if count % _VECTOR_TURN == 0:
            await asyncio.sleep(0)


def _point_text(node: NodeData, collection: str) -> str:
    """The text a node's vector is built from.

    Capped FIRST, and the capped text is what is hashed (AF-221): the cap is part of what the vector
    means, so it has to be part of the identity that decides whether to re-embed.
    """
    return cap_embedding_text(node_to_text(node), collection)


@dataclass(frozen=True, slots=True)
class _PlannedPoint:
    """A node's place in the vector index, decided without building its point (ADR-219)."""

    node: NodeData
    point_id: str
    content_hash: str


def _vector_point(project_id: str, planned: _PlannedPoint, collection: str) -> VectorPoint:
    """The point a planned node is stored as — built when its batch is sent, never all at once."""
    metadata = stringify_properties(planned.node.properties)
    metadata["project_id"] = project_id
    metadata["label"] = planned.node.label
    metadata["content_hash"] = planned.content_hash
    return VectorPoint(
        id=planned.point_id,
        fqn=Fqn(value=planned.node.fqn),
        text=_point_text(planned.node, collection),
        metadata=metadata,
    )


class _VectorSync:
    """One project's points kept in step with its nodes, the nodes offered a page at a time (ADR-219).

    What it does not do: prune before every node was offered. `finish` deletes the stored points no
    offered node named, so a pass that stopped part way must not call it — `settle` waits for the uploads
    already sent instead (`_synced` does this).

    Nothing it holds grows per node beyond ids and hashes — strings the interpreter's collector does not
    walk. A node is compared when it is offered; a changed one is held only until its batch is sent; the
    offer waits for an upload slot (`_UPSERTS_IN_FLIGHT`), so a fast reader never queues the project. The
    previous pass held a `NodeData`, a plan and a `VectorPoint` for every node: at ten times keycloak that
    was 17 full collections of the collector, the longest 371 ms (2026-10-24).
    """

    def __init__(self, stub: VectorServiceStub, project_id: str, *, full_sync: bool) -> None:
        self._stub = stub
        self._project_id = project_id
        self._full_sync = full_sync
        self._existing: dict[str, dict[str, tuple[str, str]]] = {}
        self._current: dict[str, set[str]] = {}
        self._pending: dict[str, list[_PlannedPoint]] = {}
        self._slots = asyncio.Semaphore(_UPSERTS_IN_FLIGHT)
        self._uploads: list[asyncio.Task[int]] = []
        self._offered = self._unchanged = self._batches = 0

    async def list_existing(self) -> None:
        """The stored hashes of every collection the graph pass owns — every owned label, a label the run
        carries no node of included (ADR-191: pruning only the labels a run carried kept a vanished label's
        points forever)."""
        for collection in sorted(GRAPH_OWNED_LABELS):
            self._existing[collection] = await _list_existing_hashes(
                collection, self._project_id, sorted(GRAPH_OWNED_LABELS[collection]),
            )

    async def offer(self, nodes: Iterable[NodeData]) -> None:
        """Compare each node with its stored point and send the changed ones, a batch at a time."""
        async for node in _in_turns(nodes):
            if node.label not in VECTORIZABLE_LABELS:
                continue
            collection = LABEL_TO_COLLECTION[node.label]
            point_id = analysis_point_id(node.fqn, node.label)
            content_hash = _embed_text_hash(_point_text(node, collection), collection)
            self._offered += 1
            if self._full_sync:
                self._current.setdefault(collection, set()).add(point_id)
                stored = self._existing.get(collection, {}).get(point_id)
                if stored is not None and stored[1] == content_hash:
                    self._unchanged += 1
                    continue
            pending = self._pending.setdefault(collection, [])
            pending.append(_PlannedPoint(node, point_id, content_hash))
            if len(pending) >= VECTOR_BATCH_SIZE:
                await self._send(collection)

    async def _send(self, collection: str) -> None:
        """Start uploading the collection's pending batch once an upload slot is free."""
        batch = self._pending.pop(collection, [])
        if not batch:
            return
        await self._slots.acquire()
        self._batches += 1
        self._uploads.append(asyncio.create_task(self._upload(collection, batch)))

    async def _upload(self, collection: str, batch: list[_PlannedPoint]) -> int:
        try:
            points = [_vector_point(self._project_id, planned, collection) for planned in batch]
            await self._stub.upsert(UpsertRequest(collection_name=collection, points=points))
            return len(points)
        finally:
            self._slots.release()

    async def settle(self) -> int:
        """Wait for every upload sent; the points written. A failed batch is logged, not raised."""
        results = await asyncio.gather(*self._uploads, return_exceptions=True)
        self._uploads.clear()
        written = 0
        for result in results:
            if isinstance(result, BaseException):
                logger.warning("Vector batch upsert failed: %s", result)
            else:
                written += result
        return written

    async def finish(self) -> int:
        """Send what is pending, wait for every upload, then prune: every node has been offered."""
        for collection in list(self._pending):
            await self._send(collection)
        written = await self.settle()
        for collection, existing in self._existing.items():
            current = self._current.get(collection, set())
            stale = [raw async for norm, (raw, _h) in _in_turns(existing.items()) if norm not in current]
            await _delete_points(self._stub, collection, stale)
        logger.info(
            "Vector store: %d/%d point(s) unchanged → skipped (no re-embed), "
            "%d batch(es) to embed (full_sync=%s)",
            self._unchanged, self._offered, self._batches, self._full_sync,
        )
        return written


async def _synced(
    project_id: str, offer: Callable[[_VectorSync], Awaitable[None]], *, full_sync: bool,
) -> int:
    """Run *offer* against one `_VectorSync` of the project; the points written.

    A full sync lists the stored hashes first and prunes after; an offer that raises prunes nothing and
    waits for the uploads it already started.
    """
    stub, channel = create_stub(VectorServiceStub, settings.vector_service_host)
    try:
        sync = _VectorSync(stub, project_id, full_sync=full_sync)
        if full_sync:
            await sync.list_existing()
        try:
            await offer(sync)
        except BaseException:
            await sync.settle()
            raise
        return await sync.finish()
    finally:
        await close_channel_safely(channel)


async def _refuse_foreign_labels(nodes: list[NodeData]) -> None:
    """A full sync prunes every label the graph pass owns; a node of a label another writer owns is refused."""
    labels = {node.label async for node in _in_turns(nodes)}
    foreign = sorted((labels & VECTORIZABLE_LABELS) - GRAPH_VECTORIZED_LABELS)
    if foreign:
        msg = (
            f"a full vector sync prunes every label the graph pass owns, and {foreign} "
            "belong to another writer — store them with full_sync=False"
        )
        raise ValueError(msg)


async def _store_vectors(
    project_id: str, nodes: list[NodeData], *, full_sync: bool = True,
) -> int:
    """Content-hash-synced vector store via vector-service.

    Embedding (ONNX, CPU) dominates analysis wall-clock, so we never re-embed a
    node whose text is unchanged. When ``full_sync`` (the default, used by the
    whole-project pass, where ``nodes`` is the COMPLETE set of every label the pass
    owns — `GRAPH_OWNED_LABELS`), per collection the pass writes we:

      * ask vector-service for the existing ``{point_id: content_hash}`` of the
        project's points of those labels (``ListPointHashes`` — payload-only scroll);
      * UPSERT only new/changed points (id missing or hash differs) — these are
        the only ones that hit the embedder;
      * DELETE points whose node no longer exists (id gone from the new run),
        so removed entities don't linger in search — every owned label, even one
        the run carried no node of, in every owned collection, even one it wrote
        nothing to. A node of a label the pass does not own is refused: its
        points belong to another writer, which prunes them itself.

    A no-op re-analysis therefore embeds nothing. For incremental runs
    (``full_sync=False``) ``nodes`` is only the affected subset — their old
    vectors were already dropped by ``_cleanup_affected_nodes`` — so we just
    upsert them all (they changed by definition) and never prune, which would
    wrongly delete the untouched majority.

    The nodes go through `_VectorSync`, which compares them with the stored points a turn at a time
    and sends a changed one in the batch it belongs to (ADR-219).

    Per-batch failures stay best-effort (logged, not raised); the shared-client
    deadline keeps a stuck Qdrant call from wedging the layer.
    """
    if full_sync:
        await _refuse_foreign_labels(nodes)
    elif not nodes:
        return 0

    async def _offer(sync: _VectorSync) -> None:
        await sync.offer(nodes)

    return await _synced(project_id, _offer, full_sync=full_sync)


#: The scalar columns pulled from the merged graph node so the embed text is built from a
#: node's FULL accumulated state (every layer's contribution), not one layer's fragment.
#:
#: DERIVED, not repeated (AF-223). It was a second hand-written copy of `node_to_text`'s key
#: list under a comment asking the reader to keep the two in sync, and they went out of sync:
#: this list still named `pattern_type` — which no writer writes — months after
#: `_DISCRIMINATIVE_PROPERTIES` was corrected to `type` by AF-144. Because the production
#: vectorization path selects properties HERE (`vectorize_project_from_graph`), the correction
#: never reached a single real project: every `:DetectedPattern` in every live index still
#: carried nothing but the JSON dump of `evidence`, exactly the defect ADR-077(b) recorded as
#: closed. A gate that executed the producer could not see it, because the producer was right
#: and its INPUT was starved one hop earlier.
_NODE_TEXT_FIELDS: tuple[str, ...] = (*_DISCRIMINATIVE_PROPERTIES, _FILE_PATH_PROPERTY)


def project_node_properties(values: Mapping[str, Any]) -> dict[str, str]:
    """The properties of one scanned row, as `node_to_text` will read them.

    A named function rather than a comprehension inside the scan loop so that the projection
    can be executed against the properties writers actually produce — the drift in AF-223 was
    invisible precisely because this step had no name and therefore no test.

    A missing property arrives as ``None`` (ADR-218); it and an empty string are dropped, so the
    text never carries ``name: None``. Anything else is the text it reads as — a stored ``0``
    included. The literal ``"null"`` is not dropped: it was how the map form of the reply spelled
    NULL, and no node stores it (none of the 13 fields on the stand's 4 063 480 named nodes,
    2026-10-24).
    """
    return {
        key: str(value)
        for key in _NODE_TEXT_FIELDS
        if (value := values.get(key)) not in (None, "")
    }


# Page size for the merged-graph vectorization scan. One page's worth of
# text properties must stay far below any HTTP/2 / gRPC message threshold:
# the previous single-shot query pulled EVERY node of the project in one
# unary response, which on large graphs (odoo-scale) died mid-message with
# grpclib's ``AssertionError('Received less data than expected')`` and
# killed the whole post-pipeline vectorization.
_VECTORIZE_PAGE_SIZE = 500


@retry_with_backoff(
    max_attempts=3,
    min_wait=1.0,
    max_wait=10.0,
    retry_if=_is_transient_transport_error,
)
async def _read_page(request: QueryRequest) -> list[dict[str, Any]]:
    """One page of a paged graph read, on a channel of its own.

    A fresh channel per attempt: a truncated response poisons the HTTP/2
    connection, so a retry must never reuse it.
    """
    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        return query_rows(await stub.query(request))
    finally:
        await close_channel_safely(channel)


# The pass reads the project's vectorizable nodes the way a layer is read back (ADR-220): every label at
# once, a page at a time in fqn order, through `Entity(project_id, fqn)`, a page being the keys of its
# first rows and every row of those keys. Read a label at a time through that label's fqn index, a page
# walked the fqns of every OTHER project as well: keycloak's first `Function` page passed 519 217 index
# entries (3.8 s) and its last 759 389 (14.2 s), for every label, on every pass — a cost of the
# installation, not of the project (2026-10-24). `$labels` is sorted, so a node carrying two vectorized
# labels is read under the first of them, as the pass in label order read it.
_VECTORIZE_PAGE_FIELDS = ", ".join(f"n.{field} AS {field}" for field in _NODE_TEXT_FIELDS)
_VECTORIZE_PAGE_CYPHER = f"""
    MATCH (n:Entity) USING INDEX n:Entity(project_id, fqn)
    WHERE n.project_id = $pid AND n.fqn > $after
      AND {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    WITH n ORDER BY n.project_id, n.fqn LIMIT {_VECTORIZE_PAGE_SIZE}
    WITH collect(DISTINCT n.fqn) AS page
    UNWIND page AS fqn
    MATCH (n:Entity {{project_id: $pid, fqn: fqn}})
    WHERE {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    RETURN n.fqn AS fqn, head([lbl IN $labels WHERE lbl IN labels(n)]) AS label, {_VECTORIZE_PAGE_FIELDS}
"""
# The same page within an incremental scope: only the nodes `only_fqns` names.
_VECTORIZE_SCOPED_PAGE_CYPHER = f"""
    MATCH (n:Entity) USING INDEX n:Entity(project_id, fqn)
    WHERE n.project_id = $pid AND n.fqn > $after AND n.fqn IN $fqns
      AND {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    WITH n ORDER BY n.project_id, n.fqn LIMIT {_VECTORIZE_PAGE_SIZE}
    WITH collect(DISTINCT n.fqn) AS page
    UNWIND page AS fqn
    MATCH (n:Entity {{project_id: $pid, fqn: fqn}})
    WHERE {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    RETURN n.fqn AS fqn, head([lbl IN $labels WHERE lbl IN labels(n)]) AS label, {_VECTORIZE_PAGE_FIELDS}
"""


async def vectorize_project_from_graph(
    project_id: str, *, only_fqns: set[str] | None = None,
) -> int:
    """Vectorize entities ONCE from their MERGED graph nodes (post-pipeline).

    Reads each vectorizable node's accumulated properties straight from Neo4j —
    so the embed text carries every layer's contribution (e.g. L3's
    name/signature AND any later enrichment) instead of a single layer's
    fragment. Combined with the content-hash skip this means:

      * a full run embeds each entity exactly once (was: once per emitting
        layer, overwriting each other),
      * a partial / hot run re-reads the whole merged graph but skips every
        unchanged entity, embedding only what actually changed — entities from
        layers NOT run this time persist in the graph and keep their vectors,
      * removed entities are pruned.

    ``only_fqns`` restricts the scan to a set of entity FQNs (incremental
    scope); ``None`` covers the whole project (and prunes stale vectors).

    The scan is paginated (keyset on ``n.fqn``, ADR-220) so no single gRPC
    response ever approaches transport limits — a whole-project unary pull
    truncated mid-message on large graphs. Every page await also yields to
    the event loop, keeping the activity's background heartbeat alive.
    """
    if only_fqns is not None and not only_fqns:
        return 0
    fqns_json = (
        json.dumps(sorted(only_fqns)) if only_fqns is not None else None
    )

    async def _offer(sync: _VectorSync) -> None:
        async for page in _vectorize_pages(project_id, fqns_json):
            await sync.offer(_page_nodes(page))

    # full_sync (prune stale) only on a whole-project pass; a scoped
    # incremental pass must not prune the untouched majority.
    return await _synced(project_id, _offer, full_sync=only_fqns is None)


def _vectorize_pages(project_id: str, fqns_json: str | None) -> AsyncIterator[list[dict[str, Any]]]:
    """The project's vectorizable rows — within *fqns_json* when it names a scope — a page at a time."""
    labels = json.dumps(sorted(GRAPH_VECTORIZED_LABELS))
    if fqns_json is None:
        def read(after: str) -> Awaitable[list[dict[str, Any]]]:
            return _read_page(QueryRequest(
                cypher=_VECTORIZE_PAGE_CYPHER,
                parameters={"pid": project_id, "labels": labels, "after": after},
                project_id=project_id,
            ))
    else:
        def read(after: str) -> Awaitable[list[dict[str, Any]]]:
            return _read_page(QueryRequest(
                cypher=_VECTORIZE_SCOPED_PAGE_CYPHER,
                parameters={"pid": project_id, "labels": labels, "after": after, "fqns": fqns_json},
                project_id=project_id,
            ))
    return _keyset_pages(read, "fqn", _VECTORIZE_PAGE_SIZE)


def _page_nodes(records: list[dict[str, Any]]) -> list[NodeData]:
    """The page's nodes as the vector text reads them, one per fqn.

    Two nodes of one fqn (ADR-197) arrive in the same page; the one under the first label in sorted
    order is kept, as the pass in label order kept it — the label is part of the point's id.
    """
    nodes: dict[str, NodeData] = {}
    for vals in sorted(records, key=lambda row: (row["fqn"], row["label"])):
        if vals["fqn"] not in nodes:
            nodes[vals["fqn"]] = NodeData(
                fqn=vals["fqn"], label=vals["label"], properties=project_node_properties(vals),
            )
    return list(nodes.values())


async def store_layer_results(
    project_id: str,
    layer_name: str,
    result: AnalysisResult,
    *,
    incremental_cleanup_fqns: set[str] | None = None,
    content_hash: str | None = None,
    job_id: str = "",
) -> StorageStats:
    """Store a single layer's analysis results in Neo4j and Qdrant.

    Called after each layer completes, so data is persisted immediately
    and does not accumulate in memory or Temporal payloads.

    Neo4j and Qdrant storage run in parallel via asyncio.gather().
    Uses MERGE/upsert operations — safe to retry without duplicates.

    Args:
        incremental_cleanup_fqns: If set, only delete nodes linked to these
            FQNs before re-storing (surgical cleanup for incremental analysis).
            If None, full cleanup by label (standard behavior).
        content_hash: If set, stored on the LayerMetadata node so future
            incremental runs can compare and skip if unchanged.
        job_id: The analysis job that produced this layer. Stamped on the
            LayerMetadata node so a retry can tell ITS OWN progress from a
            previous run's (see ``get_completed_layers``).
    """
    import asyncio

    stats = StorageStats()

    async def do_graph() -> tuple[int, int]:
        return await _store_graph(
            project_id, result.nodes, result.edges,
            layer_key=layer_name,
            incremental_cleanup_fqns=incremental_cleanup_fqns,
        )

    # NOTE: vectors are NOT stored per layer anymore. The same entity is
    # emitted by several layers (e.g. L3 metrics → name/signature, L6
    # conventions → naming flags) under the SAME deterministic point id, so
    # per-layer upserts overwrote each other with partial text — degrading the
    # embedding (name/signature lost) AND defeating the content-hash skip.
    # Vectorization now runs ONCE, post-pipeline, from the MERGED graph node
    # (see ``vectorize_project_from_graph``).
    graph_task = asyncio.create_task(do_graph())

    try:
        nodes_stored, edges_stored = await graph_task
        stats.nodes_stored = nodes_stored
        stats.edges_stored = edges_stored
    except Exception as exc:
        logger.exception(
            "Failed to store graph data for layer %s (project=%s)",
            layer_name, project_id,
        )
        # The caller folds this into the job's errors, so the reason reaches the analysis page
        # rather than dying in a log the reader cannot open. Logging alone is what let a refused
        # write finish as a clean green run (AF-384).
        stats.store_error = f"graph data for {layer_name}: {exc}"

    # Persist the layer metadata node so get_completed_layers() can detect which layers have
    # been stored (even when the metadata dict is empty) — but NOT after a refused data write.
    # The stamp means "this layer is done"; writing it over a refusal tells the next retry to
    # skip the layer, so the data is never stored at all. An honestly EMPTY layer must still be
    # stamped or every retry re-runs it forever — which is why this is gated on the refusal and
    # never on `nodes_stored == 0`: those two look identical here and mean opposite things.
    if stats.store_error:
        logger.warning(
            "Layer %s NOT persisted (%s) — leaving it unstamped so a retry re-runs it "
            "(project=%s)",
            layer_name, stats.store_error, project_id,
        )
        return stats

    try:
        metadata_props: dict[str, Any] = {
            "layer": layer_name,
            "metadata_json": json.dumps(result.metadata or {}, default=str),
        }
        if content_hash:
            metadata_props["content_hash"] = content_hash
        if job_id:
            metadata_props["job_id"] = job_id
        metadata_node = NodeData(
            fqn=f"{project_id}::layer_metadata/{layer_name}",
            label="LayerMetadata",
            properties=metadata_props,
        )
        await _store_graph(
            project_id, [metadata_node], [], layer_key="",
        )
    except Exception:
        logger.exception(
            "Failed to store metadata for layer %s (project=%s)",
            layer_name, project_id,
        )

    logger.info(
        "Layer %s stored: nodes=%d, edges=%d, vectors=%d (project=%s)",
        layer_name, stats.nodes_stored, stats.edges_stored,
        stats.vectors_stored, project_id,
    )
    return stats


# ---------------------------------------------------------------------------
# Layer loading from Neo4j (reverse of store_layer_results)
# ---------------------------------------------------------------------------


@dataclass
class LayerLoadConfig:
    """Which Neo4j labels and edge types belong to a layer."""

    node_labels: list[str] = field(default_factory=list)
    edge_types: list[str] = field(default_factory=list)


LAYER_LOAD_CONFIG: dict[str, LayerLoadConfig] = {
    "L1_structure": LayerLoadConfig(
        node_labels=list(ALL_GROUPING_LABELS),
        edge_types=["CONTAINS", "MAPPED_TO"],
    ),
    "L2_dependencies": LayerLoadConfig(
        node_labels=list(PACKAGE_LABELS),
        edge_types=["IMPORTS", "DEPENDS_ON"],
    ),
    "L3_metrics": LayerLoadConfig(
        node_labels=["Class", "Function", "Endpoint", "File"],
        edge_types=list(L3_EDGE_TYPES),
    ),
    "data_layer": LayerLoadConfig(
        node_labels=["Table", "Column", "DataSource"],
        edge_types=["HAS_COLUMN", "REFERENCES", "MAPS_TO"],
    ),
    "L4_architecture": LayerLoadConfig(
        node_labels=["ArchGroup"],
        edge_types=["BELONGS_TO", "ALLOWED_DEPENDENCY", "VIOLATES_DEPENDENCY"],
    ),
    "L5_patterns": LayerLoadConfig(
        node_labels=["DetectedPattern"],
        edge_types=["IMPLEMENTS_PATTERN"],
    ),
    "L6_conventions": LayerLoadConfig(
        # L6 augments existing Class/Function nodes — no exclusive labels
        node_labels=[],
        edge_types=[],
    ),
    "L7_ddd": LayerLoadConfig(
        node_labels=["BoundedContext", "Aggregate", "DomainEvent"],
        edge_types=["CONTEXT_MAP", "HAS_ROOT", "HAS_ENTITY", "PUBLISHED_BY"],
    ),
    "L8_smells": LayerLoadConfig(
        node_labels=["ArchSmell", "CodeSmell"],
        edge_types=["DETECTED_IN"],
    ),
    "git_coupling": LayerLoadConfig(
        # No exclusive nodes — COUPLED_WITH edges connect existing :File nodes.
        node_labels=[],
        edge_types=["COUPLED_WITH"],
    ),
    "L9_quality": LayerLoadConfig(
        node_labels=["QualityAssessment", "FitnessFunction"],
        edge_types=["MONITORS", "HAS_ASSESSMENT"],
    ),
    "L10_diagrams": LayerLoadConfig(
        node_labels=[],
        edge_types=[],
    ),
}


LAYER_DEPENDENCIES: dict[str, list[str]] = {
    "L2_dependencies": ["L1_structure"],
    "L3_metrics": ["L1_structure"],
    "data_layer": ["L1_structure"],
    "L4_architecture": ["L1_structure", "L2_dependencies"],
    "L5_patterns": ["L3_metrics"],
    "L6_conventions": ["L3_metrics", "L1_structure"],
    "L7_ddd": ["L1_structure", "L3_metrics", "L4_architecture", "L2_dependencies"],
    "git_coupling": ["L1_structure"],
    "L8_smells": ["L2_dependencies", "L3_metrics", "L4_architecture", "git_coupling"],
    "L9_quality": ["L2_dependencies", "L3_metrics", "L6_conventions", "L8_smells"],
    "L10_diagrams": ["L2_dependencies", "L3_metrics", "L4_architecture", "L9_quality"],
}


async def get_completed_layers(project_id: str, job_id: str = "") -> list[str]:
    """Query Neo4j for layers that already have a LayerMetadata node.

    Used on retry to skip layers that were already stored successfully,
    avoiding re-computation and re-storage of completed work.

    ``job_id`` narrows the answer to the layers THAT job stored. The metadata
    node outlives the run that wrote it, so the unscoped answer means "was this
    layer ever computed for this project" — a fine question for incremental
    resume, and the wrong one for "what does this retry still owe" (see
    ``_resolve_layers_to_run``, 2026-07-24 incident).

    Returns:
        List of layer keys (e.g. ["L1_structure", "L2_dependencies"])
        that have data stored in Neo4j for this project.
    """
    cypher = """
        MATCH (n:LayerMetadata {project_id: $pid})
        RETURN n.layer AS layer
    """
    if job_id:
        cypher = """
            MATCH (n:LayerMetadata {project_id: $pid, job_id: $job_id})
            RETURN n.layer AS layer
        """
    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        resp = await stub.query(QueryRequest(
            cypher=cypher,
            parameters={"pid": project_id, "job_id": job_id},
            project_id=project_id,
        ))
        return [
            row["layer"]
            for row in query_rows(resp)
            if row.get("layer")
        ]
    except Exception:
        logger.warning("Failed to query completed layers for %s", project_id)
        return []
    finally:
        await close_channel_safely(channel)


def get_missing_dependencies(layers_to_run: list[str]) -> set[str]:
    """Determine which layer results need to be pre-loaded from Neo4j.

    Returns layer keys that are dependencies of the requested layers
    but are NOT themselves being run (i.e., results already in Neo4j).
    """
    run_set = set(layers_to_run)
    needed: set[str] = set()
    for layer in layers_to_run:
        for dep in LAYER_DEPENDENCIES.get(layer, []):
            if dep not in run_set:
                needed.add(dep)
    return needed


# `:Entity` is on every node, so it narrows nothing: it lets the planner seek
# `Entity(project_id)` instead of an AllNodesScan of the whole store
# (test_no_lookup_by_project_scans_the_graph_neo4j). The label set arrives as a parameter, so this
# still reads every node OF THE PROJECT — which can include the governed labels the generic Query
# RPC may not read (audit AF-240). The exclusion is stated by the caller, from the registry,
# because a guard inferring it would be guessing at intent. A module constant, so the Query RPC
# plan gates read it as it runs.
#: The rows of a layer one reply carries when the layer is read back (ADR-220) — and the rest of the
#: last key's, so a page holds at most this plus one key's rows. Read in one reply, keycloak's L3 was
#: 118 MB of nodes and 172 MB of edges, and the worker's loop stood 8.6 s while it built them
#: (2026-10-24); the reply grows with the project, the page does not.
_LAYER_PAGE_ROWS = 2_000

# A layer is read back a page at a time in fqn order, through `Entity(project_id, fqn)`: equality on the
# project, a range past the last key of the page before, the order taken from the index (ADR-220). The
# ORDER BY names BOTH of the index's properties: by `fqn` alone the planner does not see the index's
# order, and every page sorted the rest of the project — 93 485 entries filtered and topped for a page of
# 2 000 in keycloak, 258 ms, a cost that grows with the project on every page (2026-10-24). The index is
# pinned (`USING INDEX`): on a store whose statistics made another index look cheaper the planner scanned
# that one and sorted, measured on a test store the same day.
# A page is the KEYS of its first rows and then every row of those keys, so two nodes sharing an fqn
# (ADR-197) never fall on two sides of a page boundary, and every edge of a source arrives in the same
# page. A node without an fqn has no place in that order and is not read: it cannot be stored again either.
# Both ends still declare what they will not reach (audit AF-240): the far end names no label.
_LOAD_NODES_CYPHER = f"""
    MATCH (n:Entity) USING INDEX n:Entity(project_id, fqn)
    WHERE n.project_id = $pid AND n.fqn > $after
      AND {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    WITH n ORDER BY n.project_id, n.fqn LIMIT {_LAYER_PAGE_ROWS}
    WITH collect(DISTINCT n.fqn) AS page
    UNWIND page AS fqn
    MATCH (n:Entity {{project_id: $pid, fqn: fqn}})
    WHERE {governed_exclusion('n')}
      AND any(lbl IN labels(n) WHERE lbl IN $labels)
    RETURN n.fqn AS fqn,
           head([lbl IN labels(n) WHERE lbl IN $labels]) AS label,
           properties(n) AS props
"""

_LOAD_EDGES_CYPHER = f"""
    MATCH (s:Entity)-[r]->(t) USING INDEX s:Entity(project_id, fqn)
    WHERE s.project_id = $pid AND s.fqn > $after
      AND {governed_exclusion('s')}
      AND {governed_exclusion('t')}
      AND type(r) IN $types
    WITH s ORDER BY s.project_id, s.fqn LIMIT {_LAYER_PAGE_ROWS}
    WITH collect(DISTINCT s.fqn) AS page
    UNWIND page AS fqn
    MATCH (s:Entity {{project_id: $pid, fqn: fqn}})-[r]->(t)
    WHERE {governed_exclusion('s')}
      AND {governed_exclusion('t')}
      AND type(r) IN $types
    RETURN s.fqn AS source_fqn, t.fqn AS target_fqn,
           type(r) AS edge_type, properties(r) AS props
"""


async def _keyset_pages(
    read: Callable[[str], Awaitable[list[dict[str, Any]]]], key: str, page_rows: int,
) -> AsyncIterator[list[dict[str, Any]]]:
    """The pages *read* answers, each asked for past the largest *key* of the page before.

    A page holds at least its first *page_rows* rows whenever the store holds that many past *after* —
    a page that re-reads every row of its keys holds more, never fewer — so a short page is the last one.
    A page that does not move past the one before would be asked for forever, and is refused.
    """
    after = ""
    while rows := await read(after):
        yield rows
        last = max(row[key] for row in rows)
        if len(rows) < page_rows:
            return
        if last <= after:
            raise RuntimeError(f"graph-service answered a page that does not move past {after!r}")
        after = last


async def _node_pages(project_id: str, labels: list[str]) -> AsyncIterator[list[NodeData]]:
    """The project's nodes of *labels*, a page at a time (ADR-220)."""
    labels_json = json.dumps(labels)
    pages = _keyset_pages(lambda after: _read_page(QueryRequest(
        cypher=_LOAD_NODES_CYPHER,
        parameters={"pid": project_id, "labels": labels_json, "after": after},
        project_id=project_id,
    )), "fqn", _LAYER_PAGE_ROWS)
    async for rows in pages:
        yield [
            NodeData(
                fqn=row["fqn"],
                label=row.get("label") or "",
                properties=_parse_stored_properties(row.get("props") or {}),
            )
            for row in rows
        ]


async def _edge_pages(project_id: str, edge_types: list[str]) -> AsyncIterator[list[EdgeData]]:
    """The project's edges of *edge_types*, a page of sources at a time (ADR-220)."""
    types_json = json.dumps(edge_types)
    pages = _keyset_pages(lambda after: _read_page(QueryRequest(
        cypher=_LOAD_EDGES_CYPHER,
        parameters={"pid": project_id, "types": types_json, "after": after},
        project_id=project_id,
    )), "source_fqn", _LAYER_PAGE_ROWS)
    async for rows in pages:
        yield [
            EdgeData(
                source_fqn=row["source_fqn"],
                target_fqn=row.get("target_fqn") or "",
                edge_type=row.get("edge_type") or "",
                properties=_parse_stored_properties(row.get("props") or {}),
            )
            for row in rows
        ]


async def _load_nodes(project_id: str, labels: list[str]) -> list[NodeData]:
    """The project's nodes of *labels*, read back a page at a time."""
    if not labels:
        return []
    return [node async for page in _node_pages(project_id, labels) for node in page]


async def _load_edges(project_id: str, edge_types: list[str]) -> list[EdgeData]:
    """The project's edges of *edge_types*, read back a page of sources at a time."""
    if not edge_types:
        return []
    return [edge async for page in _edge_pages(project_id, edge_types) for edge in page]


async def _load_metadata(project_id: str, layer_key: str) -> dict[str, Any]:
    """Load LayerMetadata node for the given layer."""
    rows = await _read_page(QueryRequest(
        cypher="""
            MATCH (n:LayerMetadata {project_id: $pid, layer: $layer})
            RETURN n.metadata_json AS metadata_json
        """,
        parameters={"pid": project_id, "layer": layer_key},
        project_id=project_id,
    ))
    for row in rows:
        return json.loads(row.get("metadata_json") or "{}")
    return {}


async def load_layer_result(
    project_id: str,
    layer_key: str,
) -> AnalysisResult | None:
    """Load a layer's AnalysisResult from Neo4j.

    Counterpart of store_layer_results().
    Returns None if no data found for this layer.

    The ``language`` field on the returned result is set to
    ``Language.PYTHON`` as a placeholder — it is not meaningful
    for loaded results and does not affect downstream behaviour.
    """
    config = LAYER_LOAD_CONFIG.get(layer_key)
    if not config:
        return None

    nodes = await _load_nodes(project_id, config.node_labels)
    edges = await _load_edges(project_id, config.edge_types)
    metadata = await _load_metadata(project_id, layer_key)
    if not nodes and not edges and not metadata:
        return None
    return AnalysisResult(
        layer=layer_key,
        language=Language.PYTHON,
        nodes=nodes,
        edges=edges,
        metadata=metadata,
    )


def rebase_fqn(fqn: str, from_project: str, to_project: str) -> str:
    """Move an FQN from one project prefix to another (ADR-061 §5, B4.1).

    Nodes are MERGEd on FQN, and an FQN is ``{project_id}::{rest}``. Persisting a
    task's working copy under an overlay ``project_id`` while its nodes still
    carry the BASE prefix would therefore not create an overlay — it would
    overwrite the project's real nodes, one MERGE at a time, with a state that
    exists only inside one agent's stand. Nothing would report it; the base
    graph would simply start describing somebody's uncommitted work.

    Running the pipeline under the overlay id instead is not the answer either:
    the task report's smell FQNs are diffed against main's, and a report keyed on
    overlay FQNs matches nothing, so every smell reads as newly introduced.

    So the analysis runs on the real project — the report stays comparable — and
    the FQNs are translated at persist time. An FQN that does not carry the
    expected prefix is returned untouched: a synthetic id built some other way is
    not something to guess at.
    """
    prefix = f"{from_project}::"
    if not fqn.startswith(prefix):
        return fqn
    return f"{to_project}::{fqn[len(prefix):]}"


def rebase_node(node: NodeData, from_project: str, to_project: str) -> NodeData:
    """A copy of *node* addressed in another project's namespace."""
    moved = replace(node, fqn=rebase_fqn(node.fqn, from_project, to_project))
    # ``properties`` may carry the FQN a second time (several layers write it
    # for convenience). Left alone it would point back at the base node and
    # readers following it would leave the overlay without noticing.
    if isinstance(moved.properties, dict) and moved.properties.get("fqn"):
        moved.properties["fqn"] = moved.fqn
    return moved


def rebase_edge(edge: EdgeData, from_project: str, to_project: str) -> EdgeData:
    """A copy of *edge* with both ends addressed in another project."""
    return replace(
        edge,
        source_fqn=rebase_fqn(edge.source_fqn, from_project, to_project),
        target_fqn=rebase_fqn(edge.target_fqn, from_project, to_project),
    )


#: Label for a node kept only so an edge has something to attach to. Reads
#: through layers must prefer the base node over one of these (ADR-061 §5, B4.3).
OVERLAY_STUB_PROPERTY = "overlay_stub"


def _node_path(node: NodeData) -> str:
    props = node.properties or {}
    return str(props.get("file_path") or props.get("path") or "")


@dataclass
class MergedGraph:
    """The folded output of every layer — what :func:`merge_layer_results` makes.

    Lives here rather than beside either caller: both the branch recompute and
    the task-local run need it, and putting it in one of them would make the
    other import its sibling for a data shape.

    Deliberately not an ``AnalysisResult``: that carries a ``layer`` and a
    ``language``, and merged output has no honest answer for either. Inventing
    them would send the fiction onward to whatever reads it next.
    """

    nodes: list[NodeData]
    edges: list[EdgeData]


def merge_layer_results(
    results: Mapping[str, AnalysisResult],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Fold per-layer analysis output into one graph (ADR-061 B4.4).

    ``run_analysis_collected`` returns one result PER LAYER, while an overlay is
    written in one piece. Storing layer by layer instead would make arrival
    order decide the content: a stub kept only so an edge has an end (B4.1.c)
    could be written after the real node and win simply by being last.

    Later layers win **per property**, as they do in the ordinary persist path:
    that path is ``SET n += $properties``, which MERGES, so a later layer
    enriches what an earlier one outlined instead of erasing it.

    This function used to claim that parity while replacing the node whole, and
    the cost was measured on the live graph (2026-09-01, stubs excluded; a rate
    rather than a count, because the two sides are different files)::

        File      extension 1.000 -> 0.179   name 1.000 -> 0.179   loc 0.882 -> 0.177
        Endpoint  path / path_pattern / http_method     0.646 -> 0.313
        PHPFile   is_test   2069 nodes -> 0

    A file is inventoried by L1 and then touched by later layers that mention
    three keys, so the eight the inventory wrote were dropped. Only labels whose
    fqn is produced by MORE THAN ONE layer were affected — which is why this was
    invisible on ``Class`` and ``Function``, and why "the mechanism is general so
    every label must lose properties" was the wrong prediction.

    **A stub is never a source of properties.** It is a husk kept only so an edge
    has an end (B4.1.c), and its ``overlay_stub`` mark is what tells a layered
    read (B4.3) to prefer the base node's full properties over this one. Merged
    into a real node the mark would make a described file read as a husk — the
    inversion the stub rule exists to prevent. So the merge branch below is
    reachable only when NEITHER side is a stub, and the mark cannot travel by
    construction rather than by care.

    What is still NOT parity, said here rather than discovered later: ``label``.
    Neo4j accumulates labels across two upserts of one fqn; :class:`NodeData`
    holds a single one, so the last layer's label is the one written. No caller
    needs the other today, and expressing it would change the node shape every
    plugin returns.

    First-appearance order is preserved so a rerun produces identical batches.
    """
    return fold_rows(
        (node for result in results.values() for node in result.nodes or []),
        (edge for result in results.values() for edge in result.edges or []),
    )


def fold_rows(
    nodes_in: Iterable[NodeData], edges_in: Iterable[EdgeData],
) -> tuple[list[NodeData], list[EdgeData]]:
    """One row per node fqn and per edge (source, target, type), folded as `merge_layer_results` says.

    A write that gathers several layers' rows — the overlay, the edit hook — sends each entity once:
    the store keeps one node per key anyway, and a write that sends two rows of one entity reads as
    a sender that named two entities alike (`graph_batch`).
    """
    nodes: dict[str, NodeData] = {}
    for node in nodes_in:
        previous = nodes.get(node.fqn)
        if previous is None:
            nodes[node.fqn] = node
        elif _is_stub(node):
            # A husk adds nothing to a node something has already described.
            continue
        elif _is_stub(previous):
            # Replace WHOLE, deliberately: merging would carry the husk's
            # `overlay_stub` into the real node's properties.
            nodes[node.fqn] = node
        else:
            nodes[node.fqn] = _enriched(previous, node)

    edges: dict[tuple[str, str, str], EdgeData] = {}
    for edge in edges_in:
        edges[(edge.source_fqn, edge.target_fqn, edge.edge_type)] = edge

    return list(nodes.values()), list(edges.values())


def _enriched(previous: NodeData, node: NodeData) -> NodeData:
    """``previous`` overlaid with ``node`` — the in-memory ``SET n +=``.

    A NEW node rather than an update: both inputs are a plugin's own result, and
    the caller still holds them. Merging in place would edit an earlier layer's
    output, so the layer that produced it would then describe something it never
    returned.
    """
    return NodeData(
        fqn=node.fqn,
        label=node.label,
        properties={**(previous.properties or {}), **(node.properties or {})},
    )


def _is_stub(node: NodeData) -> bool:
    return (node.properties or {}).get(OVERLAY_STUB_PROPERTY) == "true"


def overlay_row(node: NodeData, overlay_id: str) -> NodeRow:
    """The row an overlay node travels as: a stub only where no node stands, a real node unmarked.

    An overlay is recomputed by its `rescan` set alone (`branch_overlay`), so a stub this pass keeps
    for an edge's unchanged end can name a node an EARLIER pass wrote whole — and a plain MERGE wrote
    the stub's mark onto it, after which every reader of the line dropped it as a husk and a symbol
    the branch holds read as gone (KR-17, 2026-10-23: 79 060 real nodes so marked across ai_council's
    overlays). So a stub is `create_only`, and a real node states the mark absent, which clears one an
    earlier pass's stub left: ``SET +=`` removes no key it is not handed. Within one pass the fold
    keeps the two from meeting (`fold_rows`); across passes only the store can, and this asks it to.
    """
    row = node_row(node, overlay_id)
    if _is_stub(node):
        return replace(row, create_only=True)
    return replace(row, absent_properties=(*row.absent_properties, OVERLAY_STUB_PROPERTY))


def overlay_difference(
    nodes: Sequence[NodeData],
    edges: Sequence[EdgeData],
    changed_paths: Collection[str],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Reduce a whole-tree analysis to the overlay's DIFFERENCE (ADR-061 §5).

    The pipeline describes the entire work tree; an overlay must hold only what
    differs from the base, because a copy of 46k nodes per branch is not a design
    anyone can run.

    What is kept:

    * every node belonging to a changed file — those are the difference;
    * every edge with at least one changed end — an import ADDED by the work is a
      difference even when the thing imported did not change;
    * a **stub** for the unchanged end of such an edge.

    The stub is not decoration. The edge writer MATCHes both ends, so an edge
    pointing at a node absent from the overlay is dropped silently. Addressing
    that end at its BASE fqn instead was checked and rejected: graph reads look
    like ``MATCH (a)-[r]->(b) WHERE a.project_id = $pid`` — only the SOURCE end
    is scoped — so an edge ``base → overlay`` is matched by an ordinary base
    query and a base reader sees another task's node as its own dependency.

    Stubs carry ``overlay_stub`` so a layered read knows to prefer the base
    node's full properties over the husk (B4.3).

    An empty ``changed_paths`` yields nothing: "no files changed" is a real
    answer, and writing the whole tree because the diff came back empty is how a
    guard turns into the failure it guards against.
    """
    changed = set(changed_paths)
    if not changed:
        return [], []

    by_fqn = {n.fqn: n for n in nodes}
    kept = {n.fqn: n for n in nodes if _node_path(n) in changed}

    kept_edges: list[EdgeData] = []
    stubs: dict[str, NodeData] = {}
    for edge in edges:
        ends = (edge.source_fqn, edge.target_fqn)
        if not any(end in kept for end in ends):
            continue
        kept_edges.append(edge)
        for end in ends:
            if end in kept or end in stubs:
                continue
            original = by_fqn.get(end)
            if original is None:
                # An end the analysis never produced a node for. Nothing to
                # stand in for it, and inventing a label would put a fictional
                # node in the graph.
                continue
            stubs[end] = NodeData(
                fqn=original.fqn,
                label=original.label,
                properties={OVERLAY_STUB_PROPERTY: "true"},
            )

    # An edge whose far end could not be stubbed would be dropped by the writer
    # anyway; drop it here so the counts the caller logs are true.
    addressable = set(kept) | set(stubs)
    kept_edges = [
        e for e in kept_edges
        if e.source_fqn in addressable and e.target_fqn in addressable
    ]

    return [*kept.values(), *stubs.values()], kept_edges
