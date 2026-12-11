"""A project's graph data, deleted in bounded batches through the index (ADR-180).

What this does NOT do, first:

* **It does not decide WHETHER a project may be purged.** The caller does — the orchestrator's
  purge workflow for a project a person deleted or cleared, and the orphan purge for a scope
  state-service confirmed gone. This module only executes, and refuses what it can see is
  malformed: an empty id, an overlay id with a scope that has no meaning for it.
* **It does not delete vectors, files or rows.** Other services own those.
* **A clear (scope ``analysis``) keeps whatever the analysis did not mark** — knowledge,
  conventions, verdicts, options, branches, and every node written before the mark existed
  (``ai_council_shared.graph_origin``). It reports how much it kept, so a clear that removed
  nothing reads differently from one that had nothing to remove.
* **The listing and the description read the ``Entity(project_id)`` index**, so a node written
  without ``:Entity`` is not in them until something labels it. Every writer gives the label at
  creation (``test_every_created_node_carries_entity.py``) and graph-service's start labels the
  rest; the purge labels stragglers itself before it calls a scope empty, because it must not
  leave any behind.

Why batches a caller loops over: the delete that ran as one RPC was cut by its 120 s transport
deadline after 45 000 of 123 204 nodes (2026-09-28), and the gateway reported success. A batch
is one short transaction; a Temporal activity drives the loop, heartbeats between calls and
resumes where a failed attempt stopped, because every batch deletes what is still there.

Why a phase takes its nodes' RELATIONSHIPS first, in batches of their own: a transaction pays
for every relationship it deletes (~1 KB each on Neo4j 5.26), and a node bound says nothing
about them — one hub in a batch of 5 000 nodes overran ``dbms.memory.transaction.total.max``
and every retry failed the same way (``knowledge/note/b62a83cd01c5484fa764b231530cd98a``).
With the edges gone the node batch deletes nodes alone; it stays ``DETACH`` for an edge written
between the two phases.

Why the index is pinned (``USING INDEX``): unlabelled, each batch read the whole store —
20.4 s per batch on the stand's 3.3 M nodes against ~0.3 s by the index — and the planner's
choice between a seek and a scan drifts with statistics (ADR-137).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ai_council_shared.graph_labels import node_type_expr
from ai_council_shared.graph_origin import analysis_origin_predicate, authored_predicate
from ai_council_shared.overlays import OVERLAY_MARK, is_overlay_project_id, overlay_prefix

logger = logging.getLogger(__name__)

#: Nodes per transaction when the caller does not say. The node phase runs after the edge phase
#: has taken the nodes' relationships, so this bounds nodes, not what hangs on them.
DEFAULT_BATCH_SIZE = 5_000
#: The ceiling a caller cannot raise: one transaction must stay small enough for Neo4j's heap
#: whatever a caller asks (ADR-168: one write of a million merge pairs ran it out of heap).
MAX_BATCH_SIZE = 10_000
#: Relationships per transaction, not a caller's to set. Measured 2026-11-27 on Neo4j 5.26:
#: 980–1 050 bytes of transaction memory per deleted relationship, so this is ~20 MB against
#: the stand's 1 GiB `dbms.memory.transaction.total.max` — room for the writers beside it.
EDGE_BATCH_SIZE = 20_000

PurgeScope = Literal["all", "analysis"]

#: `DISTINCT` because an edge between two of the scope's nodes is matched from both ends. The
#: plan keeps the delete's `Eager` after the `Limit` (EXPLAIN on the stand, 2026-11-27), so a
#: batch holds its own relationships and never the scope's. `INDEX SEEK`, not `INDEX`: with the
#: expand after it the planner took the overlay prefix as a SCAN of the whole index plus a filter
#: (2026-11-27) — every batch reading every project's entries, which ADR-117 forbids.
PURGE_BASE_EDGES = """
// project-purge:base-edges
MATCH (n:Entity)
USING INDEX SEEK n:Entity(project_id)
WHERE n.project_id = $project_id
MATCH (n)-[r]-()
WITH DISTINCT r LIMIT $edge_batch_size
DELETE r
RETURN count(r) AS deleted
"""

PURGE_OVERLAY_EDGES = """
// project-purge:overlays-edges
MATCH (n:Entity)
USING INDEX SEEK n:Entity(project_id)
WHERE n.project_id STARTS WITH $overlay_prefix
MATCH (n)-[r]-()
WITH DISTINCT r LIMIT $edge_batch_size
DELETE r
RETURN count(r) AS deleted
"""

PURGE_BASE_BATCH = """
// project-purge:base
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id = $project_id
WITH n LIMIT $batch_size
DETACH DELETE n
RETURN count(n) AS deleted
"""

#: The prefix carries the separator (``overlay_prefix``), so ``p10``'s overlays are never under
#: ``p1``'s. A range seek on the same RANGE index.
PURGE_OVERLAYS_BATCH = """
// project-purge:overlays
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id STARTS WITH $overlay_prefix
WITH n LIMIT $batch_size
DETACH DELETE n
RETURN count(n) AS deleted
"""

#: A node still waiting for its `:Entity` label is outside the index. Rather than hunt the
#: project's stragglers across the store — a project read over a scan, which ADR-117 forbids —
#: the purge does what graph-service's start does (`MATCH (n) WHERE NOT n:Entity SET n:Entity`):
#: label them, whoever owns them, and let the indexed phases take this project's. It reads the
#: whole store, so it runs once a PROJECT's purge is otherwise empty — never for one overlay,
#: whose teardown the branch sweep repeats for every vanished branch every hour.
LABEL_STRAGGLERS = """
// project-purge:unlabelled
// store-wide: once per project purge that is otherwise empty; never for one overlay
MATCH (n)
WHERE NOT n:Entity
WITH n LIMIT $batch_size
SET n:Entity
RETURN count(n) AS labelled
"""

PURGE_ANALYSIS_EDGES = f"""
// project-purge:analysis-edges
MATCH (n:Entity)
USING INDEX SEEK n:Entity(project_id)
WHERE n.project_id = $project_id AND {analysis_origin_predicate("n")}
MATCH (n)-[r]-()
WITH DISTINCT r LIMIT $edge_batch_size
DELETE r
RETURN count(r) AS deleted
"""

PURGE_ANALYSIS_BATCH = f"""
// project-purge:analysis
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id = $project_id AND {analysis_origin_predicate("n")}
WITH n LIMIT $batch_size
DETACH DELETE n
RETURN count(n) AS deleted
"""

KEPT_AFTER_CLEAR = f"""
// project-purge:kept
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id = $project_id
RETURN count(n) AS kept,
       sum(CASE WHEN {authored_predicate("n")} THEN 1 ELSE 0 END) AS kept_authored
"""

#: Index-only: the project id comes from the index entry itself (`cache[n.project_id]`), so no
#: node record is read — 6.7 s for 3.29 M nodes on the stand (2026-09-28, PROFILE). An empty id
#: is not a project's (ADR-128 refuses such writes) and is left out.
LIST_PROJECT_SCOPES = """
// project-purge:list-scopes
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id IS NOT NULL AND n.project_id <> ''
RETURN split(n.project_id, $overlay_mark)[0] AS project_id, count(*) AS nodes
"""

_DESCRIBE_COLUMNS = f"""
RETURN {node_type_expr("n")} AS kind,
       count(*) AS nodes,
       sum(CASE WHEN {analysis_origin_predicate("n")} THEN 1 ELSE 0 END) AS analysis_nodes,
       sum(CASE WHEN {authored_predicate("n")} THEN 1 ELSE 0 END) AS authored_nodes,
       max(left(toString(coalesce(n.updated_at, n.created_at, '')), 19)) AS last_write
"""

DESCRIBE_BASE_SCOPE = """
// project-purge:describe-base
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id = $project_id
""" + _DESCRIBE_COLUMNS

DESCRIBE_OVERLAY_SCOPES = """
// project-purge:describe-overlays
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id STARTS WITH $overlay_prefix
""" + _DESCRIBE_COLUMNS


class PurgeStore(Protocol):
    """The two calls this module needs — `Neo4jRepository` has both (the same idiom as
    ``branch_inference.InferenceStore``: `Awaitable`, because the repository's timing decorator
    returns one)."""

    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...

    def query_readonly(
        self, cypher: str, params: dict[str, Any],
    ) -> Awaitable[list[dict[str, Any]]]: ...


@dataclass(frozen=True)
class PurgeBatch:
    """One call's answer. ``deleted == 0`` without ``done`` means the call removed
    relationships only (``edges_deleted``, a phase ending in ``-edges``) or labelled nodes that
    were outside the index (phase ``unlabelled``); the next call goes on."""

    deleted: int
    phase: str
    done: bool
    #: Scope ``analysis`` on ``done`` only: what stayed in the base scope, and how much of it is
    #: certainly someone's work. Zero on every other answer.
    kept: int = 0
    kept_authored: int = 0
    #: Relationships an edge phase removed; zero in every other answer.
    edges_deleted: int = 0


@dataclass
class ScopeDescription:
    project_id: str
    nodes: int = 0
    overlay_nodes: int = 0
    analysis_nodes: int = 0
    authored_nodes: int = 0
    #: ISO-8601 to the second; "" when no node carries a timestamp — unknown, not "long ago".
    last_write: str = ""
    nodes_by_kind: dict[str, int] = field(default_factory=dict)


def batch_size_for(requested: int) -> int:
    """0 means the default; anything above the ceiling is the ceiling; negative is refused."""
    if requested < 0:
        msg = f"a batch size cannot be negative: {requested}"
        raise ValueError(msg)
    if requested == 0:
        return DEFAULT_BATCH_SIZE
    return min(requested, MAX_BATCH_SIZE)


def _require_project(project_id: str) -> None:
    # An empty id would match every node written with `project_id = ''` — nobody's, and never
    # this caller's to delete.
    if not project_id.strip():
        msg = "a purge needs a project id; an empty one names no project"
        raise ValueError(msg)


async def _deleted(store: PurgeStore, cypher: str, **params: Any) -> int:  # noqa: ANN401 — Cypher params are dynamic
    rows = await store.query(cypher, **params)
    return int(rows[0]["deleted"]) if rows else 0


async def _phase(
    store: PurgeStore, phase: str, edges_cypher: str, nodes_cypher: str,
    **params: Any,  # noqa: ANN401 — Cypher params are dynamic
) -> PurgeBatch | None:
    """One phase's batch: its nodes' relationships while any are left, then its nodes; None
    when the phase holds nothing."""
    edges = await _deleted(store, edges_cypher, edge_batch_size=EDGE_BATCH_SIZE, **params)
    if edges:
        return PurgeBatch(deleted=0, edges_deleted=edges, phase=f"{phase}-edges", done=False)
    deleted = await _deleted(store, nodes_cypher, **params)
    if deleted:
        return PurgeBatch(deleted=deleted, phase=phase, done=False)
    return None


async def _clear_batch(
    store: PurgeStore, project_id: str, size: int, *, overlay: bool,
) -> PurgeBatch:
    """Scope ``analysis``: one batch of what the analysis marked, or ``done`` with what stayed."""
    if overlay:
        msg = (
            f"{project_id!r} is an overlay; a clear works on a project's base scope and "
            "leaves its overlays to the branch sweep that owns them"
        )
        raise ValueError(msg)
    batch = await _phase(
        store, "analysis", PURGE_ANALYSIS_EDGES, PURGE_ANALYSIS_BATCH,
        project_id=project_id, batch_size=size,
    )
    if batch:
        return batch
    rows = await store.query_readonly(KEPT_AFTER_CLEAR, {"project_id": project_id})
    row = rows[0] if rows else {}
    return PurgeBatch(
        deleted=0, phase="", done=True,
        kept=int(row.get("kept") or 0), kept_authored=int(row.get("kept_authored") or 0),
    )


async def purge_batch(
    store: PurgeStore, project_id: str, scope: PurgeScope, batch_size: int = 0,
) -> PurgeBatch:
    """Delete at most one batch of ``project_id``'s data, from the first phase that has any.

    Scope ``all``, phases in order: the base scope, every overlay under the project's prefix,
    then the labelling of nodes not yet carrying ``:Entity`` so the next call can reach them.
    For an overlay id, that overlay alone: no prefix phase (an overlay has no overlays of its
    own) and no labelling, which reads the whole store. A straggler inside an overlay is left to
    graph-service's start, which labels the same way, and to its project's purge.

    Scope ``analysis``: the base scope's nodes the analysis marked, and nothing else.

    In every phase the nodes' relationships go first (``_phase``).
    """
    _require_project(project_id)
    size = batch_size_for(batch_size)
    overlay = is_overlay_project_id(project_id)
    if scope == "analysis":
        return await _clear_batch(store, project_id, size, overlay=overlay)

    prefix = None if overlay else overlay_prefix(project_id)
    # A literal sequence, so the plan gates can read every statement this loop sends.
    for phase, edges_cypher, nodes_cypher in (
        ("base", PURGE_BASE_EDGES, PURGE_BASE_BATCH),
        ("overlays", PURGE_OVERLAY_EDGES, PURGE_OVERLAYS_BATCH),
    ):
        if phase == "overlays" and prefix is None:
            continue
        batch = await _phase(
            store, phase, edges_cypher, nodes_cypher,
            project_id=project_id, overlay_prefix=prefix, batch_size=size,
        )
        if batch:
            return batch
    if overlay:
        return PurgeBatch(deleted=0, phase="", done=True)
    rows = await store.query(LABEL_STRAGGLERS, batch_size=size)
    if rows and int(rows[0]["labelled"]):
        return PurgeBatch(deleted=0, phase="unlabelled", done=False)
    return PurgeBatch(deleted=0, phase="", done=True)


async def delete_overlay_scope(
    store: PurgeStore, overlay_id: str, batch_size: int = 0,
) -> int:
    """Tear down ONE overlay scope, looping batches to the end; returns the nodes removed.

    Refuses a base id: a project's own data is too large for one call to finish inside any
    deadline, and goes through the purge workflow's batches instead (ADR-180). An overlay is
    bounded by its branch's difference, so looping here is what every caller wants.
    """
    _require_project(overlay_id)
    if not is_overlay_project_id(overlay_id):
        msg = (
            f"{overlay_id!r} is a project's base id, not an overlay; a project's data is "
            "purged in batches by the purge workflow (PurgeProjectDataBatch, ADR-180)"
        )
        raise ValueError(msg)
    total = 0
    while True:
        batch = await purge_batch(store, overlay_id, "all", batch_size)
        total += batch.deleted
        if batch.done:
            return total


async def list_project_scopes(store: PurgeStore) -> list[tuple[str, int]]:
    """Every project id holding nodes, with how many (base plus overlays), largest first."""
    rows = await store.query_readonly(LIST_PROJECT_SCOPES, {"overlay_mark": OVERLAY_MARK})
    totals: dict[str, int] = {}
    for row in rows:
        pid = str(row["project_id"])
        totals[pid] = totals.get(pid, 0) + int(row["nodes"])
    return sorted(totals.items(), key=lambda item: (-item[1], item[0]))


def _fold(description: ScopeDescription, rows: list[dict[str, Any]], *, overlay: bool) -> None:
    for row in rows:
        count = int(row.get("nodes") or 0)
        kind = str(row.get("kind") or "")
        description.nodes += count
        if overlay:
            description.overlay_nodes += count
        description.analysis_nodes += int(row.get("analysis_nodes") or 0)
        description.authored_nodes += int(row.get("authored_nodes") or 0)
        description.nodes_by_kind[kind] = description.nodes_by_kind.get(kind, 0) + count
        written = str(row.get("last_write") or "")
        description.last_write = max(description.last_write, written)


async def describe_project_scope(store: PurgeStore, project_id: str) -> ScopeDescription:
    """What ``project_id``'s graph holds, base scope and overlays together."""
    _require_project(project_id)
    if is_overlay_project_id(project_id):
        msg = f"{project_id!r} is an overlay; describe its project instead"
        raise ValueError(msg)
    description = ScopeDescription(project_id=project_id)
    base = await store.query_readonly(DESCRIBE_BASE_SCOPE, {"project_id": project_id})
    _fold(description, base, overlay=False)
    overlays = await store.query_readonly(
        DESCRIBE_OVERLAY_SCOPES, {"overlay_prefix": overlay_prefix(project_id)},
    )
    _fold(description, overlays, overlay=True)
    return description
