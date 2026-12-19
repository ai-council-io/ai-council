"""Entity search and usages domain logic."""

from __future__ import annotations

import difflib
import logging
import re
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import (
    GOVERNED_LABELS,
    governed_exclusion,
    project_scope_match,
    repository_flag,
)
from ai_council_shared.testness import TEST_DIR_PARTS, TEST_LEADING_WORDS

from graph_service.domain import file_scope
from graph_service.domain.call_coverage import coverage_of
from graph_service.domain.fqn import ensure_display_name, resolve_fqn
from graph_service.domain.query_expansion import (
    expand_query,
    lexical_rank_expression,
    name_hit_count_expression,
)
from graph_service.queries.edges import USAGE_EDGES
from graph_service.queries.helpers import NT_N, NT_USER, int_or_none

if TYPE_CHECKING:
    from collections.abc import Sequence

    from graph_service.repository import GraphQuery, Neo4jRepository

logger = logging.getLogger(__name__)


class SearchRefusedError(ValueError):
    """A filter this search cannot apply as asked — the caller's to fix (INVALID_ARGUMENT).

    The alternative it replaces was worse than an error: a label or a property key the search did
    not recognise was DROPPED, and the query ran unfiltered. `label="Table"` returned thirty
    directories and files, which a caller reads as "the tables" (2026-09-22). A filter narrows the
    answer or refuses; it never quietly widens it.
    """


#: The labels the graph holds, as Neo4j itself reports them. A label filter is checked against
#: THIS, not against a list typed here: the typed list (`_VALID_LABELS`, removed) knew about thirty
#: labels, the analysis writes over a hundred, and one outside the list — `Table`, `DataSource` —
#: vanished from the query without a word. A label a new analysis layer writes is searchable the
#: moment it exists.
LABEL_CATALOG_CYPHER = "CALL db.labels() YIELD label RETURN label"

#: The one shape a label may have. It is interpolated into the pattern (Cypher cannot take a label
#: as a parameter), so the shape check is what keeps it a label rather than a clause.
_LABEL_SHAPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Where a governed node is read instead. Search is not its reader: the readers below apply who may
#: see an entry — drafts, deletion, archival, provisional stamps (ADR-078) — and this query applies
#: none of it. A governed label with no row here still refuses; it only names its reader less well.
_GOVERNED_READERS = {
    "KnowledgeEntry": "list_knowledge / get_knowledge (search_code already appends visible entries)",
    "Convention": "list_conventions / check_conventions_before_editing",
    "KnowledgeClaim": (
        "list_knowledge / get_knowledge — a claim is its entry's position on a line and is read "
        "with the entry"
    ),
    "ClaimReviewRequest": (
        "the project's Knowledge review page and System Health → Knowledge review — a request is "
        "one entry's review on one line"
    ),
    "KnowledgeRevision": (
        "list_knowledge / get_knowledge — a revision is one line's text of an entry, and the reader gets the "
        "text its line sees"
    ),
}

#: The property filters this search accepts — an API vocabulary, not a completeness registry: each
#: is a property a caller may pin (endpoint metadata), and a key outside it is REFUSED rather than
#: ignored, so a misspelling cannot turn a filtered search into an unfiltered one.
_VALID_FILTER_KEYS = frozenset({
    "endpoint_type", "protocol", "direction", "framework",
    "queue_name", "http_method", "path_pattern",
    "rpc_service", "rpc_method", "confidence",
})


async def _resolve_label(repo: GraphQuery, label: str) -> str:
    """The graph's own spelling of ``label``, or :class:`SearchRefusedError` saying why not.

    What this does NOT do: say whether THIS project has nodes with the label. The catalog is the
    store's; a label another project uses is valid here and simply matches nothing, which is a true
    empty answer rather than a widened one.
    """
    wanted = label.strip()
    if not _LABEL_SHAPE.match(wanted):
        msg = f"`{label}` is not a node label: a label is one identifier, such as Class or Table"
        raise SearchRefusedError(msg)
    governed = next((g for g in sorted(GOVERNED_LABELS) if g.lower() == wanted.lower()), None)
    if governed is not None:
        reader = _GOVERNED_READERS.get(governed, "the call that serves it")
        msg = (
            f"`{governed}` nodes are not searched here — this search does not apply who may see "
            f"them. Read them with {reader}"
        )
        raise SearchRefusedError(msg)
    rows = await repo.query(LABEL_CATALOG_CYPHER)
    catalog = sorted({str(row["label"]) for row in rows if row.get("label")})
    if wanted in catalog:
        return wanted
    by_case = [known for known in catalog if known.lower() == wanted.lower()]
    if len(by_case) == 1:
        return by_case[0]
    folded = {known.lower(): known for known in catalog if known not in GOVERNED_LABELS}
    nearest = [folded[k] for k in difflib.get_close_matches(wanted.lower(), list(folded), n=5)]
    hint = (
        f"the nearest it holds: {', '.join(nearest)}" if nearest
        else "get_project_overview lists the node types a project has"
    )
    msg = f"the graph holds no label `{wanted}` — {hint}"
    raise SearchRefusedError(msg)


#: Finds the repository segments of a project. They are read from the GRAPH — `Directory`
#: nodes carrying `is_repository` — rather than from a list anyone maintains, so a repository
#: added later is handled without its author knowing this query exists.
#:
#: `is_repository` is stored as the string `"true"`; `repository_flag` reads every spelling.
REPO_SEGMENTS_CYPHER = (
    project_scope_match("d", "Directory") + f"AND {repository_flag('d')} RETURN d.name AS name"
)

#: Strips the FQN's structural head so a lexical match cannot land inside it (AM-4.7).
#:
#: A stored FQN is ``<project_uuid>::<layer>/<repo>/<path>`` (or ``…/<repo>.<dotted>``), and
#: none of the three head components carries information the caller asked for: the caller is
#: already scoped by ``n.project_id``, there is an explicit ``label`` parameter for the layer,
#: and the repo segment is the same for every node in the repository. Matching them means any
#: query that is a substring of the repository name matches EVERY node in the project —
#: measured on the live graph, `i-counc` returned `.dockerignore` and `.env.example`.
#:
#: The repo segment is dropped only when it IS a repo, because a purely structural rule is
#: wrong in both directions: ``table/orders`` would become empty and stop being findable at
#: all, and ``quality/maintainability.analysability`` would lose ``maintainability``.
#:
#: The segment boundary is whichever of ``/`` or ``.`` comes first, because both separators
#: occur: ``file/<repo>/path`` and ``python_class/<repo>.dotted.path``.
_FQN_TAIL_CHAIN = (
    # 1. drop `<project_id>::`
    "WITH n, CASE WHEN n.fqn STARTS WITH n.project_id + '::' "
    "THEN substring(n.fqn, size(n.project_id) + 2) ELSE n.fqn END AS ap "
    # 2. drop `<layer>/`
    "WITH n, ap, head(split(ap, '/')) AS layer "
    "WITH n, CASE WHEN size(ap) > size(layer) "
    "THEN substring(ap, size(layer) + 1) ELSE '' END AS al "
    # 3. find the first path segment, by whichever separator comes first
    "WITH n, al, head(split(al, '/')) AS seg_slash, head(split(al, '.')) AS seg_dot "
    "WITH n, al, CASE WHEN size(seg_slash) < size(seg_dot) "
    "THEN seg_slash ELSE seg_dot END AS first_seg "
    # 4. drop it only if it is a repository of this project
    "WITH n, CASE WHEN toLower(first_seg) IN $repos AND size(al) > size(first_seg) "
    "THEN substring(al, size(first_seg) + 1) ELSE al END AS head_stripped "
    # 5. drop a repo segment that sits DEEPER than first. Not every FQN puts it first:
    #    an external finding is `external_finding/<source>/<repo>/<id>`, so step 4 stops at
    #    `sonarqube` and leaves the repo behind — measured, it was half of the 46 900 rows
    #    that `council` still matched on the live graph after step 4 alone.
    #    Padding with `/` and matching `/<repo>/` keeps this WHOLE-SEGMENT: a blunt
    #    `replace(tail, repo, '')` would be catastrophic for a short repo name, turning
    #    `build` into `bld` for a repository called `ui`.
    "WITH n, reduce(acc = '/' + head_stripped + '/', r IN $repos | "
    "replace(acc, '/' + r + '/', '/')) AS fqn_tail "
)


async def _repo_segments(repo: Neo4jRepository, project_id: str) -> list[str]:
    """Lowercased repository segment names for a project, or ``[]``.

    An empty list is a correct, safe answer and not a degradation: `_FQN_TAIL_CHAIN` then
    strips only the project prefix and the layer, which is still strictly better than
    matching the whole FQN. A project with no repository markers — the reference fixtures,
    for instance — must keep returning results rather than silently returning none.
    """
    rows = await repo.query(REPO_SEGMENTS_CYPHER, pid=project_id)
    return [
        str(row["name"]).lower()
        for row in rows
        if row.get("name")
    ]


def _build_filter_conditions(
    filters: dict[str, str] | None,
) -> tuple[list[str], dict[str, str]]:
    """Build Cypher property filter conditions and corresponding parameters.

    Returns (condition_clauses, extra_params) where extra_params maps
    ``filter_0``, ``filter_1``, ... to their values.
    """
    conditions: list[str] = []
    extra_params: dict[str, str] = {}
    if not filters:
        return conditions, extra_params
    for i, (key, value) in enumerate(filters.items()):
        if key not in _VALID_FILTER_KEYS:
            msg = f"`{key}` is not a filter this search accepts; it takes {', '.join(sorted(_VALID_FILTER_KEYS))}"
            raise SearchRefusedError(msg)
        param_name = f"filter_{i}"
        conditions.append(f"n.{key} = ${param_name}")
        extra_params[param_name] = value
    return conditions, extra_params


#: Whether ``n`` is test code (ADR-204), as a real boolean or NULL. The writer stores the string
#: ``"true"`` (`node_row`), but older writes left ``"True"`` and BOOLEAN, so every spelling is
#: decoded here by comparison — and a node that never carried the mark stays NULL, unknown,
#: rather than becoming ``false``.
IS_TEST_N = (
    "CASE WHEN n.is_test IS NULL THEN NULL "
    "ELSE toLower(toString(n.is_test)) = 'true' END"
)


def _build_search_cypher(
    query: str,
    label: str,
    filters: dict[str, str] | None,
) -> tuple[str, dict[str, Any]]:
    """Build a Cypher search query with optional label and property filters.

    Returns (cypher_string, extra_params) where extra_params contains the
    filter values keyed as ``filter_0``, ``filter_1``, etc., plus ``terms``
    — the expanded lexical terms (AM-4.2).

    ## Why the match runs over a list of terms

    A single `CONTAINS` made `k8s` and `kubernetes` different searches: an agent that
    guessed the wrong spelling of a well-known synonym found nothing. `expand_query`
    turns the query into the terms worth matching, and the row matches if ANY of them
    hits — one list parameter rather than an OR chain built into the query string, so
    the cypher stays a literal and the caller's promise to the repository holds.

    ## The ordering is part of the feature, not a detail

    More terms match more rows, and this used to order by `n.name` alone, which would
    let an expanded hit sort above the entity the caller literally typed. The rank
    sorts exact first, prefix second, phrase-in-name third, expansion last, so recall
    grows strictly BELOW the exact answer.

    Within a tier the sort is by how many terms the NAME matched (descending) and then by
    name length (AM-4.8). A multi-word query has no exact or prefix match by construction, so
    without those two keys every row tied and the winner was decided alphabetically — on the
    live graph `orders table` put `table/orders` at position 14. Shorter name first is the
    field-length intuition: the term accounts for more of `orders` than of
    `InMemoryOrderRepository`.

    ## The match runs against the FQN TAIL, not the whole FQN

    See `_FQN_TAIL_CHAIN`. The raw FQN is still used as a CHEAP PRE-FILTER before the tail is
    computed, which is sound because the tail is always a substring of the FQN: any row the
    tail can match, the FQN matches too. So the expensive per-row string work only runs on
    rows that already passed, and an ordinary query pays what it paid before.

    ## Which nodes it may return at all

    ``label`` arrives already resolved against the graph's own catalog (`_resolve_label`); the
    shape check here is the last line, because the label is interpolated into the query. The match
    starts from `Entity(project_id)` with or without a label (`project_scope_match`), and the label
    is a test on the rows found there: a label has no index on `project_id`, so `(n:Function)`
    read every Function of every project (knowledge/note/a517d71ff0434151af5df6c46c42b417).

    Governed nodes (`KnowledgeEntry`, `Convention`) are excluded from EVERY search: their readers
    apply who may see an entry, and this query applies none of it. Until 2026-09-22 a label-less
    search returned them — `q="decision/"` answered 50 knowledge entries of 50, drafts and deleted
    ones included.
    """
    if label and not _LABEL_SHAPE.match(label):
        msg = f"`{label}` is not a node label: a label is one identifier, such as Class or Table"
        raise SearchRefusedError(msg)
    match_clause = project_scope_match("n", label or None)

    conditions: list[str] = [governed_exclusion("n")]
    filter_conditions, extra_params_str = _build_filter_conditions(filters)
    extra_params: dict[str, Any] = dict(extra_params_str)

    terms = [term.lower() for term in expand_query(query)]
    if terms:
        # Pre-filter on the raw FQN: a superset of the tail match, so it cannot drop a row
        # the real condition would keep.
        conditions.append(
            "any(term IN $terms WHERE toLower(n.fqn) CONTAINS term "
            "OR toLower(coalesce(n.name, '')) CONTAINS term)"
        )
        extra_params["terms"] = terms

    conditions.extend(filter_conditions)

    where = ("AND " + " AND ".join(conditions) + " ") if conditions else ""

    if terms:
        tail_stage = _FQN_TAIL_CHAIN + (
            "WHERE any(term IN $terms "
            "WHERE toLower(coalesce(n.name, '')) CONTAINS term "
            "OR toLower(fqn_tail) CONTAINS term) "
        )
        rank_projection = (
            f", {lexical_rank_expression()} AS rank, "
            f"{name_hit_count_expression()} AS name_hits "
        )
        # Name length discriminates ONLY among rows whose NAME matched. The benchmark
        # caught this: applied unconditionally it dropped `q-persistence-module` from
        # recall@10 0.750 to 0.250, because for a query that matched only the PATH every
        # short method name (`add`, `get_by_id`) sorted above `InMemoryBookRepository`.
        # Length is the field-length intuition — the term accounts for more of a short name
        # — and that reasoning simply does not apply when the term is not in the name at
        # all. There it is not a weak signal but a systematic bias towards methods.
        order_by = (
            "ORDER BY rank, name_hits DESC, "
            "CASE WHEN name_hits > 0 THEN size(coalesce(n.name, '')) ELSE 0 END, "
            "n.name "
        )
    else:
        tail_stage = ""
        rank_projection = ", null AS rank, null AS name_hits "
        order_by = "ORDER BY n.name "

    matches = match_clause + where + tail_stage
    cypher = (
        matches + "WITH n" + rank_projection + order_by + "LIMIT toInteger($limit) "
        + f"WITH collect(n {{.fqn, .name, .loc, .start_line, node_type: {NT_N}, "
        f"file_path: {file_scope.declared_in('n')}, is_test: {IS_TEST_N}, rank: rank, "
        "name_hits: name_hits}) AS results "
        # A short page already contains every match. Collect only the bounded page.
        f"RETURN results, CASE WHEN size(results) < toInteger($limit) THEN size(results) "
        f"ELSE COUNT {{ {matches}RETURN n }} END AS total"
    )
    return cypher, extra_params

# `:Entity` on the target lets the planner seek it by fqn; unlabelled, the query read every
# usage relationship in the store and filtered. Which relationships ARE usages is decided once,
# in `graph_service.queries.edges` — a class mapped onto a table uses it as surely as a call.
_USAGE_ROWS = (
    f"MATCH (user)-[r:{USAGE_EDGES}]->"
    "(n:Entity {fqn: $fqn, project_id: $pid}) "
    "WHERE user.project_id = $pid "
    # Older nodes lack is_test. Use the same FQN segment rules as the old MCP filter for them.
    "WITH user, r, coalesce(user.fqn, '') AS scoped_fqn "
    "WITH user, r, CASE WHEN scoped_fqn CONTAINS '::' "
    "THEN substring(scoped_fqn, size(split(scoped_fqn, '::')[0]) + 2) ELSE scoped_fqn END AS local_fqn "
    "WITH user, r, CASE WHEN local_fqn CONTAINS '/' "
    "THEN substring(local_fqn, size(split(local_fqn, '/')[0]) + 1) ELSE local_fqn END AS importable "
    "WITH DISTINCT user.fqn AS fqn, user.name AS name, "
    f"{NT_USER} AS node_type, type(r) AS edge_type, r.provenance AS provenance, "
    "r.candidates AS candidates, "
    f"{file_scope.declared_in('user')} AS file_path, "
    "user.start_line AS start_line, coalesce(toLower(toString(user.is_test)) = 'true', "
    "any(segment IN split(toLower(importable), '.') WHERE segment IN $test_dir_parts "
    "OR split(replace(segment, '-', '_'), '_')[0] IN $test_leading_words)) AS is_test "
)

USAGES_CYPHER = (
    f"CALL () {{ {_USAGE_ROWS}"
    "WHERE NOT $exclude_tests OR NOT is_test "
    "WITH fqn, name, node_type, edge_type, provenance, candidates, file_path, start_line "
    "ORDER BY file_path, toInteger(start_line), fqn, edge_type, provenance, candidates LIMIT toInteger($limit) "
    "RETURN collect({fqn: fqn, name: name, node_type: node_type, edge_type: edge_type, "
    "provenance: provenance, candidates: candidates, file_path: file_path, start_line: start_line}) AS usages } "
    f"CALL () {{ {_USAGE_ROWS}"
    "RETURN count(*) AS all_usages, count(CASE WHEN $exclude_tests AND is_test THEN 1 END) AS hidden_test_usages } "
    "RETURN usages, all_usages - hidden_test_usages AS total, hidden_test_usages"
)

RESOLVE_LOCATION_CYPHER = (
    # Resolve via the node's own file_path + [start_line, end_line] range —
    # Class/Function are not reliably edge-connected to :File (they carry these
    # as properties), so an edge-based (File)-[:DEFINES]->(n) match under-resolves. `:Entity` is the
    # index key (ADR-117); the label disjunction alone planned as a union scan of every Class and
    # Function in the store.
    "MATCH (n:Entity {project_id: $pid}) "
    "WHERE n.file_path = $file_path AND (n:Class OR n:Function) "
    "AND n.start_line IS NOT NULL AND n.end_line IS NOT NULL "
    "AND toInteger(n.start_line) <= $line AND $line <= toInteger(n.end_line) "
    f"RETURN n.fqn AS fqn, n.name AS name, {NT_N} AS node_type, "
    "toInteger(n.end_line) - toInteger(n.start_line) AS span "
    "ORDER BY span ASC"
)

# Map a batch of file paths to the FQNs of every entity defined in those
# files (ADR-034, T-WD-002).  Three sources are unioned:
#
#   1. Module/file-level node mapped to the File via the language layer's
#      ``MAPPED_TO`` edge (e.g. PythonModule → File, PHPFile → File).
#   2. Direct definitions in the file (Class, Function, Endpoint, ...) via
#      the universal ``DEFINES`` edge.
#   3. Class methods one hop deeper, since ``HAS_METHOD`` is the canonical
#      child relationship for Class → Function methods (matches the pattern
#      used by USAGES_CYPHER and search_entities).
#
# Unknown paths return ``fqns=[]`` rather than being elided — the caller
# (task-workspace-service.EnrichTaskDiff) needs to know which inputs had
# no match so it can drive the provisional-binding synthesis path.
#: Where a batch of entities is declared — `file_scope.declared_in`, the one answer to "which file".
#:
#: Lived in api-gateway until ADR-078. It is a graph-shape question (which edge
#: leads to a file, for which kind of node), and a thin proxy is not where the
#: graph's shape is written down.
#:
#: `:Entity` on the lookup is what lets the planner SEEK each fqn. Unlabelled, every UNWIND
#: row walked every `:File` node and its `DEFINES` edges: 80 s for fifty FQNs behind each
#: semantic search on production (2026-09-15). Every node carries `:Entity`, so the label
#: narrows nothing (tests/integration/test_lookup_by_fqn_keeps_its_answers_neo4j.py).
RESOLVE_ENTITY_FILES_CYPHER = (
    "UNWIND $fqns AS target_fqn "
    "MATCH (n:Entity {fqn: target_fqn, project_id: $pid}) "
    f"RETURN target_fqn AS fqn, {file_scope.declared_in('n')} AS file_path"
)


async def resolve_entity_files(
    repo: GraphQuery, project_id: str, fqns: list[str],
) -> dict[str, Any]:
    """Map entity FQNs to the file that defines each, as ``{fqn: path}``.

    FQNs with no file are left out rather than mapped to an empty string: the
    caller's question is "where is this", and "" is not an answer to it.
    """
    wanted = [f.strip() for f in fqns if f and f.strip()]
    if not wanted:
        return {"files": {}}
    rows = await repo.query(RESOLVE_ENTITY_FILES_CYPHER, pid=project_id, fqns=wanted)
    files = {
        str(row["fqn"]): str(row["file_path"])
        for row in rows
        if row.get("fqn") and row.get("file_path")
    }
    return {"files": files}


async def search_entities(
    repo: Neo4jRepository,
    project_id: str,
    query: str,
    limit: int = 30,
    label: str = "",
    filters: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Search for entities by FQN or name, optionally filtered by label/properties.

    ``total`` counts the full match set. ``results`` carries the ranked page.

    Each row reports HOW it matched, not only that it did (AF-143):

    * ``match_tier`` — 0 the name IS the query, 1 it starts with it, 2 it contains the whole
      phrase, 3 it matched some other way (one expanded term, or the path). Absent when the
      caller is browsing by label rather than searching.
    * ``name_hits`` — how many expanded terms the NAME matched, as opposed to the path.

    Both numbers were already computed — they are what `ORDER BY` uses — and were dropped
    when the rows were built. Dropping them meant a caller could see the ORDER but never the
    STRENGTH, so nothing downstream could tell "the entity you named" from "something whose
    path happens to contain one of your words". `rag_service` resolved question anchors off
    this RPC and therefore anchored on the latter: the nonsense question "zzqxplfhbwv
    nonexistent entity name" anchored on a directory called `Entity` and produced a confident
    page about it. A caller that can read the tier can refuse.
    """
    if label:
        label = await _resolve_label(repo, label)
    cypher, extra_params = _build_search_cypher(query, label, filters)
    if "terms" in extra_params:
        # Only the term-matching path needs the repo segments; a pure label/filter browse
        # does not compute a tail, so it must not pay for a second query.
        extra_params["repos"] = await _repo_segments(repo, project_id)
    rows = await repo.query(
        cypher, pid=project_id, query=query, limit=str(limit),
        **extra_params,
    )
    (page,) = rows
    return {
        "results": [_search_result(row) for row in page["results"]],
        "total": page["total"],
        "query": query,
    }


def _search_result(row: dict[str, Any]) -> dict[str, Any]:
    fqn = row.get("fqn", "")
    node_type = row.get("node_type", "")
    return {
        "fqn": fqn,
        "name": ensure_display_name(row.get("name"), fqn, node_type),
        "node_type": node_type,
        "loc": int_or_none(row.get("loc")),
        "file_path": row.get("file_path") or None,
        "start_line": int_or_none(row.get("start_line")),
        "match_tier": int_or_none(row.get("rank")),
        "name_hits": int_or_none(row.get("name_hits")),
        "is_test": row.get("is_test"),
    }


async def find_usages(
    repo: Neo4jRepository, project_id: str, fqn: str, limit: int = 50, *, exclude_tests: bool = False,
) -> dict[str, Any]:
    """Return one usage page and counts for the full selection.

    ``call_coverage`` says what a missing CALLS edge means in the target's language (ADR-158):
    "no caller listed" is not "nothing calls it" where call edges are not built.
    """
    full_fqn = await resolve_fqn(fqn, project_id, repo)
    (page,) = await repo.query(
        USAGES_CYPHER, fqn=full_fqn, pid=project_id, limit=str(limit),
        exclude_tests=exclude_tests, test_dir_parts=sorted(TEST_DIR_PARTS),
        test_leading_words=sorted(TEST_LEADING_WORDS),
    )
    return {
        "target_fqn": full_fqn, "usages": [_usage_row(row) for row in page["usages"]],
        "total": page["total"], "hidden_test_usages": page["hidden_test_usages"],
        "call_coverage": await coverage_of(repo, project_id, [full_fqn]),
    }


def _usage_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "fqn": row.get("fqn", ""),
        "name": row.get("name", ""),
        "node_type": row.get("node_type", ""),
        "edge_type": row.get("edge_type", ""),
        "provenance": row.get("provenance") or "INFERRED",
        "candidates": int_or_none(row.get("candidates")),
        "file_path": row.get("file_path") or None,
        "start_line": int_or_none(row.get("start_line")),
    }


async def map_paths_to_fqn(
    repo: Neo4jRepository,
    project_id: str,
    paths: list[str],
    repo_roots: Sequence[str] = (),
) -> dict[str, Any]:
    """Map a batch of file paths to the FQNs of the entities each file speaks for.

    One entry per input path, keyed by the caller's own spelling:

    * ``stored_path`` — the spelling the PROJECT holds the file under, which is what a path-keyed
      read (problems, findings) has to use. A workspace task's machine sends a path from the
      repository root while the graph may store it with the repository segment in front, and the
      two are different strings.
    * ``fqns`` — the file, its modules and everything they define. Empty means the graph holds no
      such file, which is the signal the caller turns into a provisional binding
      (ADR-034 §"Two-phase enrichment").
    * ``ambiguous`` — the stored paths this one path could mean, when it means two files. Empty
      ``fqns`` with a non-empty ``ambiguous`` is "two files, and here they are", NOT "not in the
      graph": the caller owes its reader the difference.

    The resolution is `file_scope.entities_for_paths` and nothing else. This function used to hold
    a resolver of its own — equality against ``:File.path`` — which the convention "A file path
    reaches graph entities only through file_scope" forbids and which answered nothing for every
    project storing paths with a repository segment (ADR-186, amended 2026-10-16).
    """
    if not paths:
        return {"entries": []}
    # The caller's spelling is the response key, so it can map the answer back without knowing
    # how the resolver normalises. The first input wins a collision: two spellings that resolve to
    # one file are one logical path, and the proto treats ``paths`` as a set.
    asked = list(dict.fromkeys(path for path in paths if path))
    ties: dict[str, list[str]] = {}
    found = await file_scope.entities_for_paths(
        repo, asked, project_id, repo_roots=repo_roots, ties=ties,
    )
    return {"entries": [
        {
            "path": path,
            "stored_path": found[path].stored if path in found else "",
            "fqns": list(found[path].fqns) if path in found else [],
            "ambiguous": ties.get(path, []),
        }
        for path in asked
    ]}


async def resolve_location(
    repo: Neo4jRepository,
    project_id: str,
    file_path: str,
    line: int,
    repo_roots: Sequence[str] = (),
) -> dict[str, Any]:
    """Resolve a file path + line to the innermost containing Class/Function FQN.

    The path is resolved to the project's own spelling first (`file_scope.anchors_for_paths`, the
    one road from a path to what the graph holds) and the range read is made with THAT. The
    caller's spelling and the project's are routinely different — the code browser sends what a
    search result printed, an agent sends a repository-relative path, and a project may store the
    file with its repository segment in front — and comparing the two answers nothing. A path
    naming two files answers nothing rather than whichever row came first.

    Entities carry ``file_path`` + ``[start_line, end_line]`` as properties (and are
    not reliably edge-connected to :File), so resolution is a direct range
    containment over those properties, picking the smallest containing span — a line
    inside a method resolves to the method, not its enclosing class. A line inside
    no entity (module-level code) yields a null FQN so callers fall back to file
    granularity.
    """
    anchors = await file_scope.anchors_for_paths(
        repo, [file_path], [project_id], repo_roots,
    )
    found = anchors.get(file_path)
    if not found:
        return {"fqn": None, "name": None, "node_type": None}
    stored = file_scope.reader_anchor(found, project_id).path
    rows = await repo.query(
        RESOLVE_LOCATION_CYPHER, pid=project_id, file_path=stored, line=line,
    )
    if not rows:
        return {"fqn": None, "name": None, "node_type": None}
    best = min(rows, key=lambda r: int_or_none(r.get("span")) or 0)
    return {
        "fqn": best.get("fqn"),
        "name": best.get("name"),
        "node_type": best.get("node_type"),
    }
