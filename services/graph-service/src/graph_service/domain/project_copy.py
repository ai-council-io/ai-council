"""A project's graph copied into another project in bounded batches — the purge read backwards (2026-10-28).

The owner's benchmark measures an agent against an exact copy of a frozen project, made for each
measurement and deleted after it (`knowledge/decision/997d641bb20546a2b38aece08e82cedd`). Built from the
general roads the copy would not be exact: `Query` refuses the governed labels (knowledge, conventions,
claims, review requests) and `BatchUpsert` writes every value as a string and stamps `updated_at`, so
dates, lists and timestamps would change; the knowledge import recomputes links and drops tombstones.
This module is graph-service's own operation on its own store, like the purge: it reads the source's
nodes and edges with their values as they are and writes them into the target.

What changes, and nothing else:

* every string value, and every string inside a list, has the source project's id replaced by the
  target's, and each pair of ``rewrites`` applied (a repository id is the case it exists for);
* the target's nodes therefore carry the target's ``project_id`` and fqn.

What it does NOT do:

* **It does not decide whether a copy is exact.** `digest_page` does, read off both projects the same
  way; the caller compares. A target that held something before the copy, a writer that touched either
  side during it, a value the driver could not carry back unchanged — each shows up as a difference
  there, not as a promise here.
* **It does not copy overlays.** A source with any is refused: an overlay is derived from a branch and
  rebuilt by the branch sweep, and a copy that silently left them behind would differ from its source.
* **It does not copy an edge that leaves the project or enters it from another.** Either is refused by
  name: the target could not hold the same edge without reaching into a third project.
* **It does not touch vectors, rows or files.** Other services own those.

Why batches a caller loops over, and why the reads pin the composite index: the same reasons as the
purge (ADR-180) — a copy of 530 203 nodes cannot finish inside one RPC deadline, and a keyset page over
``Entity(project_id, fqn)`` costs the same at the end of a project as at its start (ADR-220).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ai_council_shared.graph_labels import base_entity_mark
from ai_council_shared.identifier_spellings import spelled_pairs
from ai_council_shared.overlays import is_overlay_project_id, overlay_prefix

#: Source nodes per call when the caller does not say.
DEFAULT_BATCH_SIZE = 1_000
#: The ceiling a caller cannot raise: one read page and one node write stay small (ADR-168).
MAX_BATCH_SIZE = 5_000
#: Edges per write statement. A batch of nodes does not bound its edges — one keycloak node has 1 103
#: outgoing (`tests/scale_profile.LARGEST_LAYER_READ_BACK`) — so the edge writes are cut here.
EDGE_WRITE_CHUNK = 5_000

CopyPhase = Literal["nodes", "edges"]

READ_NODES = """
// project-copy:read-nodes
MATCH (n:Entity)
USING INDEX n:Entity(project_id, fqn)
WHERE n.project_id = $project_id AND n.fqn > $after
WITH n ORDER BY n.fqn LIMIT $batch_size
RETURN n.fqn AS fqn, labels(n) AS labels, properties(n) AS props
"""

#: `SET m = row.props` replaces every property, so a node the target held already under the same fqn —
#: a default convention seeded before the copy reached it — ends with the source's values. The labels
#: travel as a parameter (`$(...)`, Neo4j 5.26), so no name is spliced into the statement. The base mark
#: is the store's own rule for every base node; a source node that lacked it shows in the digest.
WRITE_NODES = f"""
// project-copy:write-nodes
UNWIND $rows AS row
MERGE (m:Entity {{project_id: $target, fqn: row.fqn}})
SET m = row.props
SET m:$(row.labels)
{base_entity_mark("m")}
RETURN count(m) AS written
"""

#: OPTIONAL, so a page whose nodes carry no edge still reports where it ended.
READ_EDGES = """
// project-copy:read-edges
MATCH (a:Entity)
USING INDEX a:Entity(project_id, fqn)
WHERE a.project_id = $project_id AND a.fqn > $after
WITH a ORDER BY a.fqn LIMIT $batch_size
OPTIONAL MATCH (a)-[r]->(b)
RETURN a.fqn AS a, type(r) AS type, properties(r) AS props, b.fqn AS b, b.project_id AS b_project
"""

FOREIGN_INCOMING = """
// project-copy:foreign-incoming
MATCH (a:Entity)
USING INDEX a:Entity(project_id, fqn)
WHERE a.project_id = $project_id AND a.fqn > $after
WITH a ORDER BY a.fqn LIMIT $batch_size
MATCH (x)-[r]->(a)
WHERE x.project_id IS NULL OR x.project_id <> $project_id
RETURN x.fqn AS x, type(r) AS type, a.fqn AS a
LIMIT 1
"""

#: One row an edge as the source holds it — type, ends and every value — with how many such edges it holds
#: (`copies`, `_edge_rows`). A source may hold parallel edges of one type between one pair: the versions of one
#: relationship (`VERSIONED_EDGE`, `edge_versioning` — the old one closed when the analysis of an accepted
#: result changed it, the new one open from then; 61 beyond one an edge over 47 pairs in a copy that took four
#: results, 2026-11-05), and edges alike in every value. Each is created where the target lacks it; an edge the
#: target already holds alike is counted, not written again, so a batch written twice — its answer lost after
#: the commit — adds nothing. `written` is what the target holds of each row, which the caller compares with
#: what was read: the target holding more is a difference too.
WRITE_EDGES = """
// project-copy:write-edges
UNWIND $rows AS row
MATCH (a:Entity {project_id: $target, fqn: row.a})
MATCH (b:Entity {project_id: $target, fqn: row.b})
OPTIONAL MATCH (a)-[r:$(row.type)]->(b) WHERE properties(r) = row.props
WITH a, b, row, count(r) AS held
FOREACH (i IN range(held + 1, row.copies) | CREATE (a)-[e:$(row.type)]->(b) SET e = row.props)
RETURN sum(CASE WHEN held > row.copies THEN held ELSE row.copies END) AS written
"""

SOURCE_OVERLAYS = """
// project-copy:source-overlays
MATCH (n:Entity)
USING INDEX n:Entity(project_id)
WHERE n.project_id STARTS WITH $overlay_prefix
WITH n LIMIT 1
RETURN count(n) AS found
"""

DIGEST_PAGE = """
// project-copy:digest
MATCH (n:Entity)
USING INDEX n:Entity(project_id, fqn)
WHERE n.project_id = $project_id AND n.fqn > $after
WITH n ORDER BY n.fqn LIMIT $batch_size
OPTIONAL MATCH (n)-[r]->(b)
WITH n, collect(CASE WHEN r IS NULL THEN NULL ELSE {type: type(r), props: properties(r), b: b.fqn} END) AS out
RETURN n.fqn AS fqn, labels(n) AS labels, properties(n) AS props, out
"""


class CopyRefusedError(Exception):
    """The source holds something an exact copy cannot carry, or the target did not take a write."""


class CopyStore(Protocol):
    """The two calls this module needs — `Neo4jRepository` has both (the idiom of `PurgeStore`)."""

    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...

    def query_readonly(
        self, cypher: str, params: dict[str, Any],
    ) -> Awaitable[list[dict[str, Any]]]: ...


@dataclass(frozen=True)
class CopyBatch:
    """One call's answer: what it read from the source and what the target confirmed writing."""

    read: int
    written: int
    next_after: str
    done: bool


@dataclass
class DigestPage:
    """One page of a project's fingerprint. Pages add: counts sum, ``total`` sums modulo 2**256."""

    nodes: int = 0
    edges: int = 0
    nodes_by_label: Counter[str] = field(default_factory=Counter)
    edges_by_type: Counter[str] = field(default_factory=Counter)
    total: int = 0
    next_after: str = ""
    done: bool = False
    #: Values holding one of the traces asked for, and the first few of them as `fqn · key`.
    traced: int = 0
    traced_examples: list[str] = field(default_factory=list)


#: Examples a page names of the values it found a trace in: enough to see where, not a listing.
TRACED_EXAMPLES = 3


def batch_size_for(requested: int) -> int:
    """0 means the default; anything above the ceiling is the ceiling; negative is refused."""
    if requested < 0:
        msg = f"a batch size cannot be negative: {requested}"
        raise ValueError(msg)
    return DEFAULT_BATCH_SIZE if requested == 0 else min(requested, MAX_BATCH_SIZE)


def _require_base(project_id: str, role: str) -> None:
    if not project_id.strip():
        msg = f"a copy needs a {role} project id; an empty one names no project"
        raise ValueError(msg)
    if is_overlay_project_id(project_id):
        msg = f"{project_id!r} is an overlay; a copy reads and writes a project's base scope"
        raise ValueError(msg)


def replacements(source: str, target: str, rewrites: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """The pairs every string value passes through: the project id first, then ``rewrites`` — each in
    every spelling the product derives from an id (`ai_council_shared.identifier_spellings`).

    Refused: a pair that is empty or maps a string to itself, and a replacement that contains a string
    some pair replaces — then the result would depend on the order the pairs run in.
    """
    _require_base(source, "source")
    _require_base(target, "target")
    if source == target:
        msg = f"a project cannot be copied onto itself ({source})"
        raise ValueError(msg)
    pairs = spelled_pairs(((source, target), *rewrites.items()))
    for old, new in pairs:
        if not old or not new or old == new:
            msg = f"a rewrite needs two different non-empty strings, not {old!r} -> {new!r}"
            raise ValueError(msg)
    for _, new in pairs:
        if any(old in new for old, _ in pairs):
            msg = f"the replacement {new!r} contains a string the copy replaces; the result would depend on order"
            raise ValueError(msg)
    return pairs


def rewrite(value: Any, pairs: tuple[tuple[str, str], ...]) -> Any:  # noqa: ANN401 — any stored value
    """``value`` with every pair replaced in its strings; dates and numbers pass as they are."""
    if isinstance(value, str):
        for old, new in pairs:
            value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [rewrite(item, pairs) for item in value]
    return value


@dataclass(frozen=True)
class CopyPage:
    """What one call copies: which half, from where, into where, past which source fqn."""

    source: str
    target: str
    phase: CopyPhase
    after: str = ""
    batch_size: int = 0
    rewrites: Mapping[str, str] = field(default_factory=dict)


async def copy_batch(store: CopyStore, page: CopyPage) -> CopyBatch:
    """Copy one page of the source's nodes (phase ``nodes``) or their outgoing edges (phase ``edges``).

    The caller runs ``nodes`` to its end before ``edges``: an edge is written between nodes found in the
    target, and an edge whose end is not there yet is refused rather than dropped.
    """
    pairs = replacements(page.source, page.target, page.rewrites)
    params = {"project_id": page.source, "after": page.after, "batch_size": batch_size_for(page.batch_size)}
    if page.phase == "nodes":
        if not page.after:
            await _refuse_overlays(store, page.source)
        return await _copy_nodes(store, page.target, params, pairs)
    return await _copy_edges(store, page.source, page.target, params, pairs)


async def _refuse_overlays(store: CopyStore, source: str) -> None:
    rows = await store.query_readonly(SOURCE_OVERLAYS, {"overlay_prefix": overlay_prefix(source)})
    if rows and int(rows[0]["found"]):
        msg = (
            f"project {source} has branch overlays; a copy carries the base scope only, and a copy without "
            "them would differ from its source"
        )
        raise CopyRefusedError(msg)


async def _copy_nodes(
    store: CopyStore, target: str, params: dict[str, Any], pairs: tuple[tuple[str, str], ...],
) -> CopyBatch:
    page = await store.query_readonly(READ_NODES, params)
    rows = [
        {"fqn": rewrite(r["fqn"], pairs), "labels": list(r["labels"]),
         "props": {key: rewrite(value, pairs) for key, value in r["props"].items()}}
        for r in page
    ]
    written = await _written(store, WRITE_NODES, rows, target) if rows else 0
    if written != len(rows):
        msg = f"the target took {written} of {len(rows)} nodes after {params['after']!r}"
        raise CopyRefusedError(msg)
    return CopyBatch(
        read=len(page), written=written, next_after=str(page[-1]["fqn"]) if page else params["after"],
        done=len(page) < params["batch_size"],
    )


async def _copy_edges(
    store: CopyStore, source: str, target: str, params: dict[str, Any], pairs: tuple[tuple[str, str], ...],
) -> CopyBatch:
    page = await store.query_readonly(READ_EDGES, params)
    foreign = await store.query_readonly(FOREIGN_INCOMING, params)
    if foreign:
        f = foreign[0]
        msg = f"{f['x']} -[{f['type']}]-> {f['a']} enters project {source} from another; a copy cannot hold it"
        raise CopyRefusedError(msg)
    edges = [r for r in page if r["type"] is not None]
    for r in edges:
        if r["b_project"] != source:
            msg = f"{r['a']} -[{r['type']}]-> {r['b']} leaves project {source}; a copy cannot hold it"
            raise CopyRefusedError(msg)
    rows = _edge_rows(edges, pairs)
    written = 0
    for start in range(0, len(rows), EDGE_WRITE_CHUNK):
        written += await _written(store, WRITE_EDGES, rows[start:start + EDGE_WRITE_CHUNK], target)
    if written != len(edges):
        msg = (
            f"the target holds {written} of the {len(edges)} edges read after {params['after']!r}: an edge needs "
            "both its nodes in the target — the nodes phase runs to its end first — and an edge it holds beyond "
            "the source's is a difference too"
        )
        raise CopyRefusedError(msg)
    # The page is ordered by fqn before the OPTIONAL MATCH, which keeps no promise about the order after
    # it; the cursor is the largest source fqn the page reached.
    sources = {str(r["a"]) for r in page}
    return CopyBatch(
        read=len(edges), written=written, next_after=max(sources, default=params["after"]),
        done=len(sources) < params["batch_size"],
    )


def _edge_rows(edges: list[dict[str, Any]], pairs: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
    """The page's edges in the target's ids, one row for each distinct edge with how many the source holds —
    grouped before the page is cut into statements, so one edge's twins are never written by two of them."""
    rows: dict[str, dict[str, Any]] = {}
    for r in edges:
        row = {"a": rewrite(r["a"], pairs), "type": r["type"], "b": rewrite(r["b"], pairs),
               "props": {key: rewrite(value, pairs) for key, value in r["props"].items()}}
        key = json.dumps(row, sort_keys=True, default=repr)
        rows.setdefault(key, row | {"copies": 0})["copies"] += 1
    return list(rows.values())


async def _written(store: CopyStore, cypher: str, rows: list[dict[str, Any]], target: str) -> int:
    answer = await store.query(cypher, rows=rows, target=target)
    return int(answer[0]["written"]) if answer else 0


def _canonical(value: Any, pairs: tuple[tuple[str, str], ...]) -> Any:  # noqa: ANN401 — any stored value
    """A value in a form that is equal only when the stored values are: a date never equals the string of
    its text, an integer never equals the float of the same number."""
    if isinstance(value, str):
        return rewrite(value, pairs)
    if isinstance(value, list):
        return [_canonical(item, pairs) for item in value]
    if isinstance(value, bool):
        return {"bool": value}
    if isinstance(value, int):
        return {"int": value}
    if isinstance(value, float):
        return {"float": repr(value)}
    return {type(value).__name__: str(value)}


def _trace(digest: DigestPage, fqn: str, values: Any, traces: tuple[str, ...]) -> None:  # noqa: ANN401
    """Count each value — a string, or a list holding one — that holds any of ``traces``."""
    if not traces:
        return
    for key, value in values:
        items = value if isinstance(value, list) else [value]
        if any(isinstance(item, str) and any(t in item for t in traces) for item in items):
            digest.traced += 1
            if len(digest.traced_examples) < TRACED_EXAMPLES:
                digest.traced_examples.append(f"{fqn} · {key}")


def _fingerprint(item: list[Any]) -> int:
    text = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return int.from_bytes(hashlib.sha256(text.encode()).digest(), "big")


@dataclass(frozen=True)
class DigestAsk:
    """What one digest page reads: past which fqn, how many nodes, what may differ, what must be absent.

    ``placeholders`` are the strings replaced before hashing — the project id and a repository id, by a
    name both sides share — in every spelling the product derives from an id. ``traces`` are strings the
    project must not hold: a copy is asked for the start of each source id. A value holding one is counted
    as it was stored, before any placeholder: this search shares no rule with the copy, so it finds what
    the copy's own replacements missed.
    """

    after: str = ""
    batch_size: int = 0
    placeholders: Mapping[str, str] = field(default_factory=dict)
    traces: tuple[str, ...] = ()


async def digest_page(store: CopyStore, project_id: str, ask: DigestAsk | None = None) -> DigestPage:
    """One page of ``project_id``'s fingerprint: its nodes and their outgoing edges, every string read
    with the placeholders replaced, each row hashed, the hashes summed.

    A sum, so the order rows arrive in does not matter, and two copies agree exactly when they hold the
    same rows. The placeholders name what is allowed to differ — the project id, a repository id —
    and every other byte of every value is in the hash: labels, property names, value types, dates
    to the nanosecond, list order.
    """
    _require_base(project_id, "digested")
    ask = ask or DigestAsk()
    pairs = spelled_pairs(ask.placeholders.items())
    size = batch_size_for(ask.batch_size)
    page = await store.query_readonly(DIGEST_PAGE, {"project_id": project_id, "after": ask.after, "batch_size": size})
    digest = DigestPage(next_after=ask.after, done=len(page) < size)
    for row in page:
        _add_row(digest, row, pairs, ask.traces)
    return digest


_MODULUS = 1 << 256


def _add_row(digest: DigestPage, row: Mapping[str, Any], pairs: tuple[tuple[str, str], ...],
             traces: tuple[str, ...]) -> None:
    """One node and its outgoing edges into the page: counted, hashed, searched for traces."""
    labels = sorted(row["labels"])
    fqn = _canonical(row["fqn"], pairs)
    digest.nodes += 1
    digest.nodes_by_label.update(labels)
    props = {key: _canonical(value, pairs) for key, value in row["props"].items()}
    digest.total = (digest.total + _fingerprint(["node", labels, props])) % _MODULUS
    _trace(digest, str(row["fqn"]), row["props"].items(), traces)
    for edge in row["out"]:
        digest.edges += 1
        digest.edges_by_type[edge["type"]] += 1
        edge_props = {key: _canonical(value, pairs) for key, value in edge["props"].items()}
        item = ["edge", fqn, edge["type"], _canonical(edge["b"], pairs), edge_props]
        digest.total = (digest.total + _fingerprint(item)) % _MODULUS
        _trace(digest, str(row["fqn"]), [*edge["props"].items(), (f"-[{edge['type']}]->", edge["b"])], traces)
    digest.next_after = max(digest.next_after, str(row["fqn"]))
