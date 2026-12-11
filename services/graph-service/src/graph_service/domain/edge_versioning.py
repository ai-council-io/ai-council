"""Which edges changed, decided by content hash rather than by diff analysis (AM-9.2).

ADR-063 chose hashing over incremental diff analysis: the writer does not need to know WHAT
changed in the code to know an edge changed — comparing the new edge's content hash against the
stored one suffices. Edge identity is (source, target, type), so the "the class moved to another
file" tangle that a full node diff drags along never arises. That is what makes this an order of
magnitude smaller than the prerequisite it replaces.

## The entire risk of this block sits in one boundary

An edge absent from a run means one of two completely different things:

* the relationship is gone — it **disappeared**, and its interval should close;
* **the run did not look there** — a scoped re-analysis, a partial run, a failed layer. Closing
  the interval then stamps `valid_until` on a LIVE edge, which is a silent lie about history and
  the worst thing this block could produce.

So deletion is gated on scope, and an EMPTY scope retires nothing: a run that reported no scope
told us nothing about what still exists. That is the rule `analysis_worker.storage`'s scoped
cleanup already follows (`if not affected_fqns: return`), applied here knowingly rather than
inherited — ADR-063 asked for exactly that.

Observation is different: seeing an edge is direct evidence it exists, so `appeared` and
`changed` need no scope at all. Scope gates only the claim that something STOPPED existing.

## A line of development is a graph scope (ADR-064)

ADR-063(a) originally kept time off branches, because an overlay edge and a superseded edge are
both "not the current base edge" and a naive implementation cannot tell them apart. ADR-064
supersedes that: a line IS a `project_id` — the project's own for the base line, an overlay id
(ADR-061 §5) for a branch — so the two are never in one result set unless a reader explicitly
asks for both scopes, and then every row knows which scope it came from.

Nothing in this module needed changing for that. Every function here takes a `project_id` and
filters by it, so it was always line-agnostic; ADR-063(a) was a decision not to CALL it for
overlay scopes, never a property of the code.

## What is versioned, and why not everything

`ai_council_shared.versioned_edges.VERSIONED_EDGE_KINDS` — the architectural kinds only. That is
ADR-063's own point 6 ("version only the edge kinds whose history someone wants"), which the ADR
demanded and left open. See that module for the criterion.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_batch import LAYER_STORE_PROPERTY
from ai_council_shared.metrics import record_edge_history_volume
from ai_council_shared.versioned_edges import VERSIONED_EDGE_LABEL

if TYPE_CHECKING:
    from graph_service.repository import GraphQuery

__all__ = [
    "EdgeKey",
    "EdgePlan",
    "InstantError",
    "LayerSlice",
    "ObservedEdge",
    "StoredEdge",
    "apply_edge_plan",
    "collapse_layers",
    "edge_content_hash",
    "edges_as_of",
    "history_bounds",
    "merge_bounds",
    "normalise_instant",
    "observed_edges",
    "plan_edge_versioning",
    "reconcile_edges",
    "retention_horizon",
    "stored_edges",
    "summarise_as_of",
    "trim_history",
]

#: Excluded from the content hash: they describe WHEN an edge was true, not what it says.
#: Including them would make an edge differ from itself the moment it was versioned, so every
#: run would supersede everything — the trap ADR-053 avoided by keeping provenance out of the
#: entry hash.
#:
#: ``superseded_by`` used to be listed here and was never written by anything — a declared field
#: reads as a working link, which is why the audit flagged it (AF-62). It is gone rather than
#: implemented, and the reason is a property of THIS writer rather than a preference:
#: :func:`apply_edge_plan` closes the old version and opens the new one at the SAME instant, and
#: :func:`plan_edge_versioning` refuses two versions of one edge in a single run. So a version's
#: successor is found by exact equality — ``successor.valid_from == version.valid_until`` — not
#: by sorting timestamps, and a pointer would restate what the interval boundary already says
#: exactly. ``test_edge_versioning.py`` pins that adjacency on a three-version chain, so the
#: claim is checked rather than asserted.
_VERSIONING_PROPS = frozenset({"valid_from", "valid_until"})

#: Excluded for a different reason: the WRITER stamps these, the code does not say them.
#:
#: `BATCH_CREATE_EDGES` ends with `SET r.updated_at = datetime()` (`queries/__init__.py`), so
#: every edge in the graph carries a timestamp that moves on every single analysis run. Hashing
#: it would report EVERY edge as changed on EVERY run: the whole architecture retired and
#: reopened each time, history reduced to a log of when analyses happened, and the reader given
#: a "what changed" answer that is 100% noise. The failure is silent — the plan looks busy and
#: the writes succeed — which is precisely why it is excluded by name rather than by care.
#:
#: The criterion is "stamped by the writer, not derived from the code". It is not maintained by
#: memory: `test_edge_versioning.py` reads the writer's own Cypher and fails if a `SET r.<prop>`
#: appears there that is not listed here. `LAYER_STORE_PROPERTY` is the analysis's own stamp — the
#: layer store that last wrote the edge, new on every run — and arrives through the row's
#: properties rather than the Cypher, so the same test reads it off the analysis's `edge_row`.
_WRITER_STAMPED_PROPS = frozenset({"updated_at", LAYER_STORE_PROPERTY})

#: Everything the content hash ignores.
_NON_CONTENT_PROPS = _VERSIONING_PROPS | _WRITER_STAMPED_PROPS

#: Rows per write round-trip. The plan for a first run on a real project is the whole
#: architecture at once, and one query per edge would be thousands of round-trips.
_WRITE_CHUNK = 2000

_REL_TYPE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")


#: The one shape an instant is ever stored or compared in. Fixed width, UTC, `Z`.
_INSTANT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class InstantError(ValueError):
    """A moment that could not be understood. Named so the servicer can answer specifically."""


def normalise_instant(value: str, *, default_now: bool = False) -> str:
    """Canonicalise a moment, because the interval comparison is lexicographic.

    `valid_from <= T < valid_until` runs as a STRING comparison in Cypher, which is only a time
    comparison if every instant is written the same way. It is not enough for each value to be
    valid ISO-8601: `2026-08-15T12:00:00+03:00` is 09:00 UTC but sorts after `...T11:00:00Z`, so
    a caller in Moscow asking about noon would be served three hours of the wrong history — with
    a perfectly plausible-looking answer and nothing to indicate the offset was ignored.

    So offsets are resolved here, at the boundary, once. A bare date means midnight UTC, which
    is what "what did it look like on the 3rd" means to the person asking.

    An unparseable value RAISES rather than falling back to now. Silently reading "last tuesday"
    as the present would answer a question nobody asked, and the answer would look right.
    """
    text = (value or "").strip()
    if not text:
        if default_now:
            return datetime.now(UTC).strftime(_INSTANT_FORMAT)
        raise InstantError("an instant is required")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InstantError(
            f"{value!r} is not an ISO-8601 moment; use 2026-08-15, 2026-08-15T12:00:00Z "
            f"or an offset form like 2026-08-15T15:00:00+03:00",
        ) from exc
    # A naive value is read as UTC rather than as local time: the server's zone is an accident
    # of deployment, and inferring intent from it would make the same query answer differently
    # in two datacentres.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime(_INSTANT_FORMAT)


def _validate_kinds(kinds: Sequence[str]) -> tuple[str, ...]:
    """Return *kinds* if every one is a bare relationship type; raise otherwise.

    Relationship types cannot be Cypher parameters, so they are spliced into the query text.
    Same whitelist-then-splice rule the repository applies to node labels.
    """
    for kind in kinds:
        if not _REL_TYPE_PATTERN.match(kind):
            raise ValueError(f"invalid Neo4j relationship type {kind!r}")
    return tuple(kinds)


@dataclass(frozen=True)
class EdgeKey:
    """An edge's identity. Simpler than a node's, and deliberately so."""

    source: str
    target: str
    kind: str


@dataclass(frozen=True)
class ObservedEdge:
    """An edge this run saw, with the properties it carries."""

    key: EdgeKey
    properties: dict[str, Any] = field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        return edge_content_hash(self.properties)


@dataclass(frozen=True)
class StoredEdge:
    """An edge the graph already holds, with its current interval open."""

    key: EdgeKey
    content_hash: str
    valid_from: str


@dataclass(frozen=True)
class EdgePlan:
    """What to do, split so nothing is silently absorbed."""

    unchanged: tuple[StoredEdge, ...] = ()
    changed: tuple[ObservedEdge, ...] = ()
    appeared: tuple[ObservedEdge, ...] = ()
    disappeared: tuple[StoredEdge, ...] = ()
    #: Stored edges the run did not observe and was not entitled to judge. Reported rather
    #: than dropped: a run that silently skips edges reads as a run with nothing to do.
    out_of_scope: tuple[StoredEdge, ...] = ()

    def summary(self) -> dict[str, int]:
        return {
            "unchanged": len(self.unchanged),
            "changed": len(self.changed),
            "appeared": len(self.appeared),
            "disappeared": len(self.disappeared),
            "out_of_scope": len(self.out_of_scope),
        }


def edge_content_hash(properties: dict[str, Any]) -> str:
    """A stable hash of an edge's meaningful properties.

    Key order is normalised — otherwise every run would report every edge as changed — and two
    families of property are excluded: the versioning fields (`_VERSIONING_PROPS`) and the
    writer's own stamps (`_WRITER_STAMPED_PROPS`). Both would make an edge differ from itself
    for a reason that has nothing to do with what the edge says.
    """
    meaningful = {
        key: value
        for key, value in sorted(properties.items())
        if key not in _NON_CONTENT_PROPS
    }
    encoded = json.dumps(meaningful, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def plan_edge_versioning(
    observed: Iterable[ObservedEdge],
    stored: Iterable[StoredEdge],
    scope: set[str],
) -> EdgePlan:
    """Sort edges into the five outcomes. Pure; performs no writes.

    ``scope`` is the set of entity FQNs this run actually examined. An edge counts as in scope
    when EITHER end is in it: re-analysing a target also observes the edges pointing at it, and
    judging by source alone would retire edges nobody looked at from the other side.

    Raises on a duplicate observed key — that means the caller assembled the run wrongly, and
    versioning one relationship twice would leave two open intervals for it.
    """
    observed_by_key: dict[EdgeKey, ObservedEdge] = {}
    for edge in observed:
        if edge.key in observed_by_key:
            raise ValueError(
                f"edge {edge.key.source} -[{edge.key.kind}]-> {edge.key.target} was observed "
                "twice in one run; versioning it twice would leave two open intervals",
            )
        observed_by_key[edge.key] = edge

    stored_by_key = {edge.key: edge for edge in stored}

    unchanged: list[StoredEdge] = []
    changed: list[ObservedEdge] = []
    appeared: list[ObservedEdge] = []
    for key, edge in observed_by_key.items():
        existing = stored_by_key.get(key)
        if existing is None:
            appeared.append(edge)
        elif existing.content_hash == edge.content_hash:
            unchanged.append(existing)
        else:
            changed.append(edge)

    disappeared: list[StoredEdge] = []
    out_of_scope: list[StoredEdge] = []
    for key, edge in stored_by_key.items():
        if key in observed_by_key:
            continue
        # Deletion — and only deletion — is gated on scope. An empty scope therefore retires
        # nothing, which is the point: no evidence, no action.
        if key.source in scope or key.target in scope:
            disappeared.append(edge)
        else:
            out_of_scope.append(edge)

    return EdgePlan(
        unchanged=tuple(unchanged),
        changed=tuple(changed),
        appeared=tuple(appeared),
        disappeared=tuple(disappeared),
        out_of_scope=tuple(out_of_scope),
    )


#: Opens each edge's interval. `valid_until` is deliberately NOT set — an open interval stores
#: no end (see `decision_options`), so "currently valid" tests property existence rather than
#: comparing against null.
OPEN_EDGES_CYPHER = (
    "UNWIND $rows AS row "
    "MATCH (s:Entity {project_id: $pid, fqn: row.src}), "
    "(t:Entity {project_id: $pid, fqn: row.dst}) "
    f"CREATE (s)-[r:{VERSIONED_EDGE_LABEL} "
    "{kind: row.kind, content_hash: row.hash, valid_from: $at}]->(t) "
    "SET r += row.props "
    "RETURN count(r) AS opened"
)

#: Closes the CURRENTLY OPEN version of each edge. Scoped to `valid_until IS NULL` so a rerun
#: cannot re-close an already-retired version and move its end instant.
CLOSE_EDGES_CYPHER = (
    "UNWIND $rows AS row "
    "MATCH (s:Entity {project_id: $pid, fqn: row.src})"
    f"-[r:{VERSIONED_EDGE_LABEL} {{kind: row.kind}}]->"
    "(t:Entity {project_id: $pid, fqn: row.dst}) "
    "WHERE r.valid_until IS NULL "
    "SET r.valid_until = $at "
    "RETURN count(r) AS closed"
)

#: Edges valid at an instant. The interval is HALF-OPEN — `valid_from <= T < valid_until` —
#: because at the exact instant of a change both the retired and the new version would
#: otherwise answer, and the graph would report two contradictory truths for one moment.
EDGES_AS_OF_CYPHER = (
    "MATCH (s:Entity {project_id: $pid})"
    f"-[r:{VERSIONED_EDGE_LABEL}]->"
    "(t:Entity {project_id: $pid}) "
    "WHERE r.valid_from <= $at AND (r.valid_until IS NULL OR r.valid_until > $at) "
    "AND ($kinds = [] OR r.kind IN $kinds) "
    "RETURN s.fqn AS source, t.fqn AS target, r.kind AS kind, "
    "r.content_hash AS content_hash, r.valid_from AS valid_from, "
    "r.valid_until AS valid_until "
    "ORDER BY source, kind, target"
)

#: The open versions this scope currently holds — what a new run is compared against.
STORED_EDGES_CYPHER = (
    "MATCH (s:Entity {project_id: $pid})"
    f"-[r:{VERSIONED_EDGE_LABEL}]->"
    "(t:Entity {project_id: $pid}) "
    "WHERE r.valid_until IS NULL AND ($kinds = [] OR r.kind IN $kinds) "
    "RETURN s.fqn AS source, t.fqn AS target, r.kind AS kind, "
    "r.content_hash AS content_hash, r.valid_from AS valid_from"
)

#: How far back this scope's history goes, how much of it there is, and when it last moved.
#:
#: ``last_change_at`` exists because the answer declares its own RESOLUTION (AF-64): history
#: advances one ANALYSIS RUN at a time, so "nothing changed" is only meaningful next to the
#: moment the last run recorded. Without it a reader cannot tell a stable architecture from a
#: project whose analysis stopped running a month ago.
HISTORY_BOUNDS_CYPHER = (
    "MATCH (s:Entity {project_id: $pid})"
    f"-[r:{VERSIONED_EDGE_LABEL}]->"
    "() "
    "RETURN min(r.valid_from) AS starts_at, max(r.valid_from) AS last_change_at, "
    "count(r) AS versions, "
    "count(CASE WHEN r.valid_until IS NULL THEN 1 END) AS open_now, "
    "count(CASE WHEN r.valid_until IS NOT NULL THEN 1 END) AS closed"
)

#: Deletes CLOSED versions that fell behind the retention horizon (AF-61, ADR-063 point 6).
#:
#: ``r.valid_until IS NOT NULL`` is the whole safety property: an open version describes the
#: architecture as it stands NOW, whatever its age. A dependency that has been true for three
#: years has a three-year-old ``valid_from`` and must survive every trim, or the trim would
#: delete the present while claiming to bound the past.
TRIM_HISTORY_CYPHER = (
    "MATCH (s:Entity {project_id: $pid})"
    f"-[r:{VERSIONED_EDGE_LABEL}]->"
    "() "
    "WHERE r.valid_until IS NOT NULL AND r.valid_until < $horizon "
    "WITH r LIMIT $limit "
    "DELETE r "
    "RETURN count(r) AS trimmed"
)

#: Rows per trim round-trip. A first trim on a long-lived install can face tens of thousands of
#: closed versions, and one unbounded DELETE would hold a transaction open across all of them.
_TRIM_CHUNK = 5000


def _observed_edges_cypher(kinds: Sequence[str]) -> str:
    """Read the REAL edges of a scope — the ones the analysis wrote.

    Both ends are scoped to the same ``project_id``. Scoping only the source is the known
    hazard the overlay code documents (`storage.overlay_difference`): with the target
    unscoped, an edge from a base node into an overlay node is matched by an ordinary base
    query, and a base reader is served somebody's branch as their own dependency.
    """
    pattern = "|".join(_validate_kinds(kinds))
    return (
        f"MATCH (s:Entity {{project_id: $pid}})-[r:{pattern}]->(t:Entity {{project_id: $pid}}) "
        "RETURN s.fqn AS source, t.fqn AS target, type(r) AS kind, properties(r) AS props"
    )


def _chunks(rows: list[dict[str, Any]]) -> Iterable[list[dict[str, Any]]]:
    for start in range(0, len(rows), _WRITE_CHUNK):
        yield rows[start:start + _WRITE_CHUNK]


async def apply_edge_plan(
    repo: GraphQuery, project_id: str, plan: EdgePlan, at: str,
) -> dict[str, int]:
    """Write a plan's consequences and report what happened.

    A CHANGED edge is closed and reopened at the same instant, never mutated in place: the old
    content is what makes "state as of last week" answerable, and overwriting it destroys the
    only record of it.

    ``unchanged`` and ``out_of_scope`` are deliberately untouched — the second is the whole
    point of the plan's boundary (see the module docstring).

    Writes go in batches. A first run on a real project versions the whole architecture at
    once — thousands of edges — and a round-trip per edge turns seconds of work into minutes.
    """
    closing = [
        {"src": e.key.source, "dst": e.key.target, "kind": e.key.kind}
        for e in (*plan.disappeared, *plan.changed)
    ]
    for chunk in _chunks(closing):
        await repo.query(CLOSE_EDGES_CYPHER, pid=project_id, at=at, rows=chunk)

    opening = [
        {
            "src": e.key.source,
            "dst": e.key.target,
            "kind": e.key.kind,
            "hash": e.content_hash,
            "props": {
                key: value for key, value in e.properties.items()
                if key not in _NON_CONTENT_PROPS
            },
        }
        for e in (*plan.appeared, *plan.changed)
    ]
    for chunk in _chunks(opening):
        await repo.query(OPEN_EDGES_CYPHER, pid=project_id, at=at, rows=chunk)

    return {**plan.summary(), "applied_at_count": len(opening)}


async def observed_edges(
    repo: GraphQuery, project_id: str, kinds: Sequence[str],
) -> list[ObservedEdge]:
    """The real edges of ``project_id`` — a base project or an overlay (ADR-064)."""
    if not kinds:
        return []
    rows = await repo.query(_observed_edges_cypher(kinds), pid=project_id)
    return [
        ObservedEdge(
            key=EdgeKey(str(row["source"]), str(row["target"]), str(row["kind"])),
            properties=dict(row.get("props") or {}),
        )
        for row in rows
    ]


async def stored_edges(
    repo: GraphQuery, project_id: str, kinds: Sequence[str] = (),
) -> list[StoredEdge]:
    """The open versions this scope holds, shaped the way the planner wants them."""
    rows = await repo.query(STORED_EDGES_CYPHER, pid=project_id, kinds=list(kinds))
    return [
        StoredEdge(
            key=EdgeKey(str(row["source"]), str(row["target"]), str(row["kind"])),
            content_hash=str(row["content_hash"]),
            valid_from=str(row["valid_from"]),
        )
        for row in rows
    ]


async def reconcile_edges(
    repo: GraphQuery,
    project_id: str,
    *,
    kinds: Sequence[str],
    at: str,
    full_scope: bool = False,
    examined_fqns: Sequence[str] = (),
    retention_days: int = 0,
) -> dict[str, Any]:
    """Bring one line's history up to date with what its graph now says.

    Reconciliation reads the RESULT of an analysis rather than intercepting the writers. Four
    places write edges today (`storage`, `reanalyze`, `task_local`, `external_findings`) and
    there will be a fifth; hooking each is a list to maintain, and the entry someone forgets to
    add is invisible — history simply stops covering one path, and nothing reports it. Reading
    the graph afterwards covers every writer by construction, including ones written later.

    ``full_scope`` says this run looked at the whole line and is therefore entitled to conclude
    that an unobserved edge is gone. A partial run passes the FQNs it examined, and a run that
    can name neither retires nothing at all — the module's central rule.

    ``retention_days`` bounds what the line KEEPS, and it runs here because this is where history
    grows: a trim on its own schedule is a second trigger to forget, while a trim on the writing
    path cannot be skipped by anything that writes. It never touches an open version — see
    :func:`trim_history`.
    """
    observed = await observed_edges(repo, project_id, kinds)
    stored = await stored_edges(repo, project_id, kinds)

    if full_scope:
        # "Everything" is not expressible as a list without lying about its size, so it is
        # resolved here: every endpoint on either side of the comparison was looked at.
        scope = {e.key.source for e in observed} | {e.key.target for e in observed}
        scope |= {e.key.source for e in stored} | {e.key.target for e in stored}
    else:
        scope = set(examined_fqns)

    plan = plan_edge_versioning(observed=observed, stored=stored, scope=scope)
    applied = await apply_edge_plan(repo, project_id, plan, at=at)

    horizon = retention_horizon(retention_days)
    trimmed = await trim_history(repo, project_id, horizon=horizon)
    # Measured AFTER the trim, because the number a reader acts on is what the line now holds.
    # Reported in the answer as well as emitted: a gauge tells an operator when the boundary
    # needs revisiting, and the answer tells whoever ran the reconciliation what it cost.
    bounds = await history_bounds(repo, project_id)
    record_edge_history_volume(
        project_id, open_versions=bounds["open_now"], closed_versions=bounds["closed"],
    )
    return {
        **applied,
        "scope": project_id,
        "kinds": list(kinds),
        "at": at,
        "full_scope": full_scope,
        "observed": len(observed),
        "scope_fqns": len(scope),
        "trimmed": trimmed,
        "retention_horizon": horizon,
        "versions": bounds["versions"],
        "open_now": bounds["open_now"],
        "closed": bounds["closed"],
    }


async def edges_as_of(
    repo: GraphQuery, project_id: str, instant: str, kinds: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Every versioned edge of this line valid at ``instant``."""
    return list(await repo.query(
        EDGES_AS_OF_CYPHER, pid=project_id, at=instant, kinds=list(kinds),
    ))


async def history_bounds(repo: GraphQuery, project_id: str) -> dict[str, Any]:
    """How far back this line's history goes, how big it is, and when it last moved.

    Separate from the slice itself because an empty slice has two unrelated causes — nothing was
    true then, or nothing was recorded yet — and a reader cannot tell them apart from the slice.
    """
    rows = await repo.query(HISTORY_BOUNDS_CYPHER, pid=project_id)
    row = rows[0] if rows else {}
    starts_at = row.get("starts_at")
    last_change = row.get("last_change_at")
    return {
        "recorded": bool(row.get("versions")),
        "starts_at": str(starts_at) if starts_at else "",
        "last_change_at": str(last_change) if last_change else "",
        "versions": int(row.get("versions") or 0),
        "open_now": int(row.get("open_now") or 0),
        "closed": int(row.get("closed") or 0),
    }


def retention_horizon(days: int, *, now: str = "") -> str:
    """The moment before which closed history is not kept. ``""`` = keep everything.

    DERIVED from the setting rather than stamped anywhere when a trim runs. A stored horizon
    would be a second source of truth about the same fact, and the two drift the first time a
    trim fails or the setting changes — after which the answer's claim about its own coverage is
    no longer what the data holds. Deriving it means the claim and the deletion cannot disagree.
    """
    if days <= 0:
        return ""
    # Canonicalised through the same door every stored instant goes through. The comparison
    # against `valid_until` is a STRING comparison, so a horizon written in any other shape
    # would be off by the width of the difference — `...:00Z` sorts AFTER `...:00.123456Z`,
    # which would quietly trim a fraction of a second more than the window says.
    reference = datetime.strptime(
        normalise_instant(now, default_now=True), _INSTANT_FORMAT,
    ).replace(tzinfo=UTC)
    return (reference - timedelta(days=days)).strftime(_INSTANT_FORMAT)


async def trim_history(
    repo: GraphQuery, project_id: str, *, horizon: str,
) -> int:
    """Delete CLOSED versions that fell behind ``horizon``. Returns how many went.

    Open versions are never touched, whatever their age: an interval with no end describes the
    architecture as it stands now, and an edge that has been true for three years carries a
    three-year-old ``valid_from``. Trimming by age alone would delete the present.

    This is the second of the two bounds ADR-063 point 6 allowed (the first is the edge-kind
    whitelist, ``VERSIONED_EDGE_KINDS``), and the reason it is needed as well: the whitelist caps
    how many edges have history, not how many versions each accumulates. Measured on this install
    (2026-08-19): 78 closed versions in 4 days against 8 676 live architectural edges — roughly
    a live-graph's worth of history per year, growing without limit.

    Runs on the reconciliation path rather than on a schedule of its own: history only grows
    where it is written, so bounding it where it is written needs no second trigger to forget.
    """
    if not horizon:
        return 0
    trimmed = 0
    while True:
        rows = await repo.query(
            TRIM_HISTORY_CYPHER, pid=project_id, horizon=horizon, limit=_TRIM_CHUNK,
        )
        went = int((rows[0] if rows else {}).get("trimmed") or 0)
        trimmed += went
        if went < _TRIM_CHUNK:
            return trimmed


def merge_bounds(per_layer: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One history bound for an answer assembled from several lines.

    The reader asked one question and gets one answer, so "how far back does this go" has to be
    one number too — and it is the EARLIEST of the lines consulted, not the reader's own branch.
    A branch cut yesterday has a day of history of its own while standing on years of base
    history it also serves; reporting the branch's own start would tell the reader their answer
    begins yesterday, and every base edge older than that would look like a contradiction.
    """
    starts = sorted(
        str(b.get("starts_at")) for b in per_layer if b.get("recorded") and b.get("starts_at")
    )
    return {
        "recorded": any(b.get("recorded") for b in per_layer),
        "starts_at": starts[0] if starts else "",
        "versions": sum(int(b.get("versions") or 0) for b in per_layer),
        "open_now": sum(int(b.get("open_now") or 0) for b in per_layer),
    }


@dataclass(frozen=True)
class LayerSlice:
    """One line's answer, and where that line sits relative to the reader (ADR-064)."""

    #: The ``project_id`` queried — the base project, or an overlay id.
    scope: str
    #: ``base`` | ``ancestor`` | ``branch`` | ``working``, from `visibility.ReadLayer`.
    kind: str
    branch: str = ""
    rows: tuple[dict[str, Any], ...] = ()


def _identity(row: dict[str, Any], scope: str) -> tuple[str, str, str]:
    """An edge's identity independent of the layer describing it.

    Overlay FQNs are rebased into the overlay's namespace (ADR-061 B4.1.b), so the same
    dependency is `pid::python_package/a` in the base and
    `pid::overlay/branch/r/f::python_package/a` in an overlay. Keyed on the raw FQN those are
    two different edges, both survive, and the branch overrides nothing — the layering degrades
    into concatenation, which reads as a project that has every dependency twice. Same rule
    `visibility.merge_layered` applies to nodes.
    """
    prefix = f"{scope}::"

    def strip(value: object) -> str:
        raw = str(value or "")
        return raw[len(prefix):] if raw.startswith(prefix) else raw

    return strip(row.get("source")), strip(row.get("target")), str(row.get("kind") or "")


def collapse_layers(slices: Sequence[LayerSlice]) -> list[dict[str, Any]]:
    """Collapse per-line slices into one answer, nearer lines winning.

    ``slices`` arrive in application order — base, then each ancestor from the farthest in, then
    the reader's own branch, then the task's working copy — so "later wins" is the whole rule.

    Every row is stamped with the layer it survived from, because "this dependency comes from
    your branch, not from main" is most of the value of asking from a branch at all.
    """
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for layer in slices:
        for row in layer.rows:
            identity = _identity(row, layer.scope)
            source, target, kind = identity
            merged[identity] = {
                **row,
                "source": source,
                "target": target,
                "kind": kind,
                "layer": layer.kind,
                "layer_branch": layer.branch,
            }
    return sorted(merged.values(), key=lambda r: (r["source"], r["kind"], r["target"]))


def _diff(
    before: list[dict[str, Any]], after: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    by_id_before = {(r["source"], r["target"], r["kind"]): r for r in before}
    by_id_after = {(r["source"], r["target"], r["kind"]): r for r in after}
    return {
        "appeared": [r for k, r in by_id_after.items() if k not in by_id_before],
        "disappeared": [r for k, r in by_id_before.items() if k not in by_id_after],
        "changed": [
            {**r, "previous_content_hash": by_id_before[k].get("content_hash")}
            for k, r in by_id_after.items()
            if k in by_id_before
            and by_id_before[k].get("content_hash") != r.get("content_hash")
        ],
    }


#: How each staleness reason reads to somebody who just got an answer about a branch.
#: Phrased as what it means for THIS answer, not as a status word: "base_moved" tells a reader
#: nothing, while "the base has moved since" tells them the slice may be measured against a
#: repository state that no longer exists.
_OVERLAY_LAG = {
    "never_computed": (
        "no overlay has been computed for branch {branch} yet, so this answer describes the "
        "base line; it will change once the branch's overlay is built"
    ),
    "branch_moved": (
        "the overlay for branch {branch} was computed from {computed_from}, and the branch has "
        "moved since — anything committed after that commit is not in this answer"
    ),
    "base_moved": (
        "the overlay for branch {branch} was measured against base {base_branch} at "
        "{base_computed_from}, and the base has moved since — this answer states the branch's "
        "difference from a base state that no longer exists"
    ),
    "recipe_changed": (
        "the overlay for branch {branch} was built by an earlier version of the analysis "
        "itself, so this answer may describe the branch in coordinates the rest of the graph "
        "no longer uses; it will be rebuilt from scratch on the next sweep"
    ),
    "both_moved": (
        "the overlay for branch {branch} lags on both sides: it was computed from "
        "{computed_from} against base {base_computed_from}, and both have moved since"
    ),
}


def _overlay_notes(branch: str, overlay: dict[str, str] | None) -> list[str]:
    """Say it out loud when the branch layer answering this question is behind (AF-63/AF-66).

    An overlay is a difference between two commits, and both of them move. A reader served a
    slice computed against last month's base has no way to tell — the rows look exactly like
    fresh ones — so the lag has to arrive with the answer or it does not exist for them.

    A refresh is already ordered by the time this is read (the read marks demand), so the note
    describes a state that is being corrected, not a request for the reader to do something.
    """
    if not branch or not overlay:
        return []
    template = _OVERLAY_LAG.get(str(overlay.get("reason") or ""))
    if not template:
        return []
    return [template.format(
        branch=repr(branch),
        computed_from=overlay.get("computed_from") or "(never)",
        base_branch=repr(overlay.get("base_branch") or "?"),
        base_computed_from=overlay.get("base_computed_from") or "(unrecorded)",
    ) + " — a refresh has been queued"]


#: What one step of this history means. Written into every answer (AF-64) because a timeline
#: whose resolution is unstated invites the reader to ask it questions it cannot answer: "did
#: this dependency exist at 14:05" has no answer here, only "did it exist at the analysis that
#: ran that afternoon".
HISTORY_RESOLUTION = {
    "unit": "analysis run",
    "note": (
        "history advances one analysis run at a time, not one edit at a time: the per-file "
        "re-analysis a hook triggers writes the graph but does not version it, so a relationship "
        "that appeared and vanished between two runs leaves no trace here"
    ),
}


def summarise_as_of(
    *,
    at: str,
    slices: Sequence[LayerSlice],
    bounds: dict[str, Any],
    kinds: Sequence[str] = (),
    branch: str = "",
    compare_to: str = "",
    compare_slices: Sequence[LayerSlice] = (),
    horizon: str = "",
    overlay: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Shape the answer, and say WHICH kind of nothing an empty one is.

    Five situations produce an empty or partial edge list, and four of them are not "the
    architecture had no dependencies then":

    * ``no_history`` — nothing has ever been versioned in this line. The reader is early, not
      wrong, and the next analysis fixes it.
    * ``before_history`` — the moment predates the first recorded version. Answering `[]` would
      claim the project had no architecture last year, a statement we have no basis for.
    * ``before_retention`` — the moment is behind the retention horizon, so the versions that
      would answer it were TRIMMED (AF-61). This is the dangerous one: the surviving open
      versions still match the query, so without this case the answer would be a partial slice
      wearing the ``ok`` label — a confident half-truth rather than a refusal.
    * a branch with no overlay of its own, or one whose overlay lags — answerable, from the base
      line, but the answer has to say so; a branch reader silently served main's architecture
      will act on it.
    * ``ok`` — a real slice, each edge stamped with the line it came from.

    ``diff`` describes the transition FROM ``at`` TO ``compare_to``, in that direction, whichever
    of the two instants happens to be later.
    """
    edges = collapse_layers(slices)
    own_layer = any(layer.kind in {"branch", "working"} for layer in slices)

    notes: list[str] = []
    if branch and not own_layer:
        notes.append(
            f"branch {branch!r} has no graph of its own yet, so this is the base line's "
            "history; it will differ once the branch's overlay is computed",
        )
    notes.extend(_overlay_notes(branch, overlay))

    if horizon and at and at < horizon:
        status = "before_retention"
        explanation = (
            f"closed history before {horizon} is not kept, so this moment cannot be answered "
            "in full; what survives from then are only the relationships that are STILL true, "
            "which would read as a smaller architecture rather than as a trimmed record"
        )
    elif not bounds.get("recorded"):
        status = "no_history"
        explanation = (
            "nothing has been versioned in this line yet — history starts at the next "
            "analysis, and this is not a statement about the architecture"
        )
    elif at and bounds.get("starts_at") and at < str(bounds["starts_at"]):
        status = "before_history"
        explanation = (
            f"history here is recorded from {bounds['starts_at']}, which is later than {at}; "
            "nothing is known about that moment"
        )
    else:
        status = "ok"
        explanation = ""

    answer: dict[str, Any] = {
        "at": at,
        "status": status,
        "explanation": explanation,
        "notes": notes,
        "kinds": list(kinds),
        "history": {**bounds, "retained_from": horizon},
        "resolution": dict(HISTORY_RESOLUTION),
        "line": {
            "branch": branch,
            "has_own_layer": own_layer,
            "layers": [
                {"kind": s.kind, "branch": s.branch, "edges": len(s.rows)} for s in slices
            ],
        },
        "edges": edges,
        "total": len(edges),
    }

    if compare_to:
        compared = collapse_layers(compare_slices)
        answer["compare_to"] = compare_to
        answer["compared_total"] = len(compared)
        answer["diff"] = _diff(edges, compared)
    return answer
