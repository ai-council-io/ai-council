"""The Code screen's tree, read one level at a time, and entity detail (ADR-161).

WHAT THE TREE READS DO NOT DO. They never return the tree whole: a level is one parent's children
(or the roots), a page at a time, and a reader who wants the next page or the next level asks
again. Between two such asks an analysis may rewrite the graph, so a later page can repeat or skip a
node the earlier one showed — the pages are consistent with each other only while the graph holds
still. A project written before the filesystem scan emitted its synthetic `directory/.` root shows
its orphan roots side by side rather than nested by path (the former `_renest_roots` did that; no
base project on the stand had more than one root on 2026-09-24, see ADR-161); re-analysis gives it
the single `/` root. The order is the server's (``_order_key``) and the only one — the browser does
not re-sort, so a page appended to a page stays in order.

A chain of plain directories that each hold exactly one directory is ONE row, as an IDE shows
`src/main/java`: the row is the last directory of the chain, carries the ones above it in
``folded`` and stands where the first one stands. Repositories and roots never fold, and a directory
whose one child is a file or a logical node keeps its row. The path read ends on the same rows.

Why: the whole tree left this service as one nested document. Keycloak's was 20 639 703 bytes,
built and sent so that the browser could draw the few dozen rows a first render shows (measured
2026-09-23, item 7 of ``knowledge/note/873fe9d4fcd24ecf831cb6abc4491496``).

The tree is the FILESYSTEM plus what files define: a parent must carry one of
``FILE_TREE_PARENT_LABELS`` (Directory, File, Class, Function), applied in Cypher, so packages,
namespaces, bounded contexts and data sources — containment too, but other views' — never enter
it. Every read starts from ``:Entity`` so the planner seeks ``Entity(project_id)`` or
``Entity(fqn)`` instead of scanning the store (ADR-117).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import node_type_expr

from graph_service.domain.file_scope import CONTENT_EDGES
from graph_service.domain.fqn import (
    ensure_display_name,
    extract_display_name,
)
from graph_service.labels import FILE_TREE_PARENT_LABELS
from graph_service.queries.helpers import (
    NT_N,
    NT_SRC,
    NT_TGT,
    int_or_none,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

#: A page of one level. The default is what a person scrolls before reaching for search; the
#: ceiling bounds one answer whatever the caller asks. The largest level on the stand's four
#: biggest projects on 2026-09-24 held 1 170 children (a directory of language files), three more
#: held over 500 — probe in ADR-161.
TREE_PAGE_DEFAULT = 200
TREE_PAGE_MAX = 1000

#: The deepest chain the path read follows. The deepest tree on the stand is a Java method under
#: some twenty directories; this only keeps a malformed cycle from walking without end.
_MAX_TREE_DEPTH = 64


class TreeParentNotFoundError(LookupError):
    """The level asked for belongs to no node of this project's tree.

    Refused rather than answered empty: "this folder has no children" would be a statement about a
    node that is not there — a stale link, another project's node, or a package from another view.
    """


class TreePageRefusedError(ValueError):
    """A page outside ``offset >= 0`` and ``1 <= limit <= TREE_PAGE_MAX``."""


def _in_tree(var: str) -> str:
    """Cypher predicate: ``var`` is a node the tree may descend through."""
    return "(" + " OR ".join(f"{var}:{label}" for label in sorted(FILE_TREE_PARENT_LABELS)) + ")"


def _order_key(var: str) -> str:
    """THE order of a level: directories (repositories among them) first, then the name without
    case, then the fqn so equal names still have one order. Also compared with ``<`` by the path
    read, which counts what stands before a step — one expression, so the two cannot disagree."""
    return f"[CASE WHEN {var}:Directory THEN 0 ELSE 1 END, toLower(coalesce({var}.name, '')), {var}.fqn]"


def _child_count(var: str) -> str:
    """How many distinct nodes one level down from ``var`` — what the browser needs to draw a
    chevron and a count without reading the level."""
    return (
        f"CASE WHEN {_in_tree(var)} THEN "
        f"COUNT {{ MATCH ({var})-[:{CONTENT_EDGES}]->(below) RETURN DISTINCT below }} "
        "ELSE 0 END"
    )


# A root carries tree children and has no tree parent. `:Entity` with the project filter is the
# index seek; the NOT EXISTS reads only incoming edges of those candidates.
_ROOTS = (
    f"MATCH (root:Entity)-[:{CONTENT_EDGES}]->() "
    f"WHERE root.project_id = $pid AND {_in_tree('root')} "
    f"AND NOT EXISTS {{ MATCH (up)-[:{CONTENT_EDGES}]->(root) "
    f"WHERE {_in_tree('up')} }} "
    "WITH DISTINCT root "
)

TREE_ROOTS_TOTAL_CYPHER = _ROOTS + "RETURN count(root) AS total"

TREE_ROOTS_PAGE_CYPHER = (
    _ROOTS
    + f"ORDER BY {_order_key('root')} SKIP $offset LIMIT $limit "
    f"RETURN root.fqn AS fqn, {node_type_expr('root')} AS node_type, root.name AS name, "
    f"{_child_count('root')} AS child_count "
    f"ORDER BY {_order_key('root')}"
)

# No row: the parent is not a node of this project's tree. A row with 0: a leaf.
TREE_CHILDREN_TOTAL_CYPHER = (
    "MATCH (parent:Entity {fqn: $parent, project_id: $pid}) "
    f"WHERE {_in_tree('parent')} "
    f"RETURN COUNT {{ MATCH (parent)-[:{CONTENT_EDGES}]->(child) RETURN DISTINCT child }} AS total"
)

TREE_CHILDREN_PAGE_CYPHER = (
    f"MATCH (parent:Entity {{fqn: $parent, project_id: $pid}})-[:{CONTENT_EDGES}]->(child) "
    f"WHERE {_in_tree('parent')} "
    f"WITH DISTINCT child ORDER BY {_order_key('child')} SKIP $offset LIMIT $limit "
    f"RETURN child.fqn AS fqn, {node_type_expr('child')} AS node_type, child.name AS name, "
    f"{_child_count('child')} AS child_count "
    f"ORDER BY {_order_key('child')}"
)

# The shortest chain from a root down to the node, through tree parents only — a class a logical
# package also CONTAINS is reached through its file. Anchored on the node's own fqn; the chain is
# walked upwards from it, so `root` is bound by expansion, never by a scan.
TREE_CHAIN_CYPHER = (
    "MATCH (target:Entity {fqn: $fqn, project_id: $pid}) "
    f"MATCH walk = (root)-[:{CONTENT_EDGES}*0..{_MAX_TREE_DEPTH}]->(target) "
    f"WHERE root.project_id = $pid AND all(n IN nodes(walk) WHERE n = target OR {_in_tree('n')}) "
    f"AND {_in_tree('root')} "
    f"AND EXISTS {{ MATCH (root)-[:{CONTENT_EDGES}]->() }} "
    f"AND NOT EXISTS {{ MATCH (up)-[:{CONTENT_EDGES}]->(root) "
    f"WHERE {_in_tree('up')} }} "
    "RETURN [n IN nodes(walk) | n.fqn] AS chain ORDER BY length(walk) LIMIT 1"
)

# Where the chain's first node stands among the roots.
TREE_ROOT_INDEX_CYPHER = (
    "MATCH (node:Entity {fqn: $fqn, project_id: $pid}) "
    "RETURN COUNT { "
    + _ROOTS
    + f"WHERE {_order_key('root')} < {_order_key('node')} RETURN root }} AS index"
)

# Where each further step stands among its parent's children, all steps in one round trip.
TREE_STEP_INDEX_CYPHER = (
    "UNWIND $steps AS step "
    "MATCH (parent:Entity {fqn: step.parent_fqn, project_id: $pid})"
    f"-[:{CONTENT_EDGES}]->(node:Entity {{fqn: step.fqn, project_id: $pid}}) "
    f"WHERE {_in_tree('parent')} "
    "WITH DISTINCT step, parent, node "
    f"RETURN step.fqn AS fqn, COUNT {{ MATCH (parent)-[:{CONTENT_EDGES}]->(sibling) "
    f"WHERE {_order_key('sibling')} < {_order_key('node')} RETURN DISTINCT sibling }} AS index"
)


# Which of these nodes fold into their only child: a plain directory (a repository is a unit of its
# own) whose one tree child is a plain directory too. One row per folding node.
TREE_FOLD_CYPHER = (
    "UNWIND $fqns AS fqn "
    f"MATCH (dir:Entity {{fqn: fqn, project_id: $pid}})-[:{CONTENT_EDGES}]->(below) "
    f"WHERE {_in_tree('dir')} AND {node_type_expr('dir')} = 'Directory' "
    "WITH dir, collect(DISTINCT below) AS kids WHERE size(kids) = 1 "
    "WITH dir, kids[0] AS only "
    f"WHERE {node_type_expr('only')} = 'Directory' "
    f"RETURN dir.fqn AS fqn, only.fqn AS child_fqn, only.name AS name, {_child_count('only')} AS child_count"
)


def _level_node(row: dict[str, Any], *, is_root: bool) -> dict[str, Any]:
    fqn = str(row.get("fqn") or "")
    node_type = str(row.get("node_type") or "")
    # A root is named by its path — the synthetic `directory/.` reads as `/`, an orphan root shows
    # where it lives; a child by its own name, as the level below its parent already says where.
    name = (
        extract_display_name(fqn, node_type) if is_root
        else ensure_display_name(row.get("name"), fqn, node_type)
    )
    return {
        "fqn": fqn,
        "name": name,
        "node_type": node_type,
        "child_count": int_or_none(row.get("child_count")) or 0,
        "folded": [],
    }


async def _fold_chains(repo: Neo4jRepository, project_id: str, starts: list[str]) -> dict[str, list[dict[str, Any]]]:
    """For each start that folds, the directories below it in the chain, in order, the last one last.

    One round trip per level of the longest chain, all chains together: a chain continues only
    while its last directory holds exactly one child, and ``_MAX_TREE_DEPTH`` bounds a malformed one.
    """
    chains: dict[str, list[dict[str, Any]]] = {}
    frontier = {fqn: fqn for fqn in starts}
    for _ in range(_MAX_TREE_DEPTH):
        if not frontier:
            break
        rows = await repo.query(TREE_FOLD_CYPHER, fqns=sorted(frontier), pid=project_id)
        following: dict[str, str] = {}
        for row in rows:
            start = frontier.get(str(row.get("fqn")))
            if start is None:
                continue
            fqn = str(row.get("child_fqn") or "")
            count = int_or_none(row.get("child_count")) or 0
            chains.setdefault(start, []).append({
                "fqn": fqn,
                "name": ensure_display_name(row.get("name"), fqn, "Directory"),
                "child_count": count,
            })
            if count == 1:
                following[fqn] = start
        frontier = following
    return chains


async def _fold_level(repo: Neo4jRepository, project_id: str, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The level with each folding directory replaced by the last directory of its chain."""
    starts = [n["fqn"] for n in nodes if n["node_type"] == "Directory" and n["child_count"] == 1]
    chains = await _fold_chains(repo, project_id, starts) if starts else {}
    folded_level = []
    for node in nodes:
        chain = chains.get(node["fqn"])
        if not chain:
            folded_level.append(node)
            continue
        last = chain[-1]
        above = [{"fqn": node["fqn"], "name": node["name"]}]
        above += [{"fqn": link["fqn"], "name": link["name"]} for link in chain[:-1]]
        folded_level.append({
            "fqn": last["fqn"], "name": last["name"], "node_type": "Directory",
            "child_count": last["child_count"], "folded": above,
        })
    return folded_level


async def get_tree_level(
    repo: Neo4jRepository,
    project_id: str,
    parent_fqn: str = "",
    offset: int = 0,
    limit: int = TREE_PAGE_DEFAULT,
) -> dict[str, Any]:
    """One page of one level: the roots when ``parent_fqn`` is empty, else that node's children.

    ``total`` is the level's size and ``next_offset`` where the next page starts (``None`` on the
    last), so a page that stops short says so. Each node carries ``child_count`` and ``folded`` —
    the directories a folded row stands for above its own, empty for every other row.

    Raises:
        TreePageRefusedError: the page is outside the bounds.
        TreeParentNotFoundError: ``parent_fqn`` is not a node of this project's tree.
    """
    if offset < 0 or not 1 <= limit <= TREE_PAGE_MAX:
        raise TreePageRefusedError(
            f"a tree page needs offset >= 0 and 1 <= limit <= {TREE_PAGE_MAX}; "
            f"got offset={offset}, limit={limit}",
        )
    page = {"pid": project_id, "offset": offset, "limit": limit}
    if parent_fqn:
        totals = await repo.query(TREE_CHILDREN_TOTAL_CYPHER, parent=parent_fqn, pid=project_id)
        if not totals:
            raise TreeParentNotFoundError(
                f"{parent_fqn} is not a node of this project's code tree — the tree holds "
                "directories, files, classes and functions; re-open the tree if the project "
                "was re-analysed since this link was made",
            )
        total = int_or_none(totals[0].get("total")) or 0
        rows = (
            await repo.query(TREE_CHILDREN_PAGE_CYPHER, parent=parent_fqn, **page)
            if offset < total else []
        )
    else:
        totals = await repo.query(TREE_ROOTS_TOTAL_CYPHER, pid=project_id)
        total = int_or_none(totals[0].get("total")) if totals else 0
        total = total or 0
        rows = await repo.query(TREE_ROOTS_PAGE_CYPHER, **page) if offset < total else []
    nodes = [_level_node(row, is_root=not parent_fqn) for row in rows]
    end = offset + len(nodes)
    if parent_fqn:
        nodes = await _fold_level(repo, project_id, nodes)
    return {
        "parent_fqn": parent_fqn,
        "nodes": nodes,
        "total": total,
        "offset": offset,
        "next_offset": end if nodes and end < total else None,
    }


async def get_tree_path(repo: Neo4jRepository, project_id: str, fqn: str) -> dict[str, Any]:
    """The levels a reader opens to see ``fqn`` in the tree, and where it stands in each.

    ``steps`` runs from a root down to ``fqn``: each names its level (``parent_fqn``, empty for the
    roots) and the ``index`` the level read gives that step, so reading the level with
    ``limit >= index + 1`` shows it. A folded chain is one step on its last directory, as the level
    read draws it — also when ``fqn`` is a directory inside the chain. Empty when ``fqn`` is not in
    this project's tree — a package, a table, another project's node — which is an answer, not an
    error: the entity exists, the tree just does not draw it.
    """
    rows = await repo.query(TREE_CHAIN_CYPHER, fqn=fqn, pid=project_id)
    chain = [str(f) for f in rows[0].get("chain") or []] if rows else []
    if not chain:
        return {"fqn": fqn, "steps": []}
    pairs = [{"parent_fqn": parent, "fqn": child} for parent, child in zip(chain, chain[1:], strict=False)]
    root_rows, step_rows = await asyncio.gather(
        repo.query(TREE_ROOT_INDEX_CYPHER, fqn=chain[0], pid=project_id),
        repo.query(TREE_STEP_INDEX_CYPHER, steps=pairs, pid=project_id) if pairs else _no_rows(),
    )
    index_of = {str(r.get("fqn")): int_or_none(r.get("index")) or 0 for r in step_rows}
    root_index = int_or_none(root_rows[0].get("index")) if root_rows else 0
    steps = [{"parent_fqn": "", "fqn": chain[0], "index": root_index or 0}]
    steps.extend({**pair, "index": index_of.get(pair["fqn"], 0)} for pair in pairs)
    return {"fqn": fqn, "steps": await _fold_path(repo, project_id, steps)}


async def _fold_path(repo: Neo4jRepository, project_id: str, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The steps as the folded level read draws them: a chain is one step, ending on its last directory.

    The chain is followed past the target, so a path to a directory in the middle of one ends on
    the row that directory is drawn in. The first step is a root, and roots never fold.
    """
    chains = await _fold_chains(repo, project_id, [s["fqn"] for s in steps[1:]]) if len(steps) > 1 else {}
    folded = steps[:1]
    i = 1
    while i < len(steps):
        step = steps[i]
        chain = chains.get(step["fqn"])
        if not chain:
            folded.append(step)
            i += 1
            continue
        members = {link["fqn"] for link in chain}
        i += 1
        while i < len(steps) and steps[i]["fqn"] in members:
            i += 1
        folded.append({"parent_fqn": step["parent_fqn"], "fqn": chain[-1]["fqn"], "index": step["index"]})
    return folded


async def _no_rows() -> list[dict[str, Any]]:
    return []


# The four lookups below find ONE entity by fqn. `:Entity` is what gives the planner an index to
# seek with; unlabelled, each walked every node (1.2 M on production) or every relationship of a
# type. Every node carries `:Entity`, so the label narrows nothing.
NODE_PROPS_CYPHER = (
    "MATCH (n:Entity) WHERE n.fqn = $fqn AND n.project_id = $pid "
    f"RETURN n, {NT_N} AS node_type"
)

INCOMING_CYPHER = (
    "MATCH (src)-[r]->(n:Entity) WHERE n.fqn = $fqn AND n.project_id = $pid "
    "AND NOT type(r) IN ['CONTAINS', 'DEFINES', 'HAS_METHOD'] "
    f"RETURN src.fqn AS fqn, src.name AS name, {NT_SRC} AS node_type, "
    "type(r) AS rel_type LIMIT 50"
)

OUTGOING_CYPHER = (
    "MATCH (n:Entity)-[r]->(tgt) WHERE n.fqn = $fqn AND n.project_id = $pid "
    "AND NOT type(r) IN ['CONTAINS', 'DEFINES', 'HAS_METHOD'] "
    f"RETURN tgt.fqn AS fqn, tgt.name AS name, {NT_TGT} AS node_type, "
    "type(r) AS rel_type LIMIT 50"
)

METHODS_CYPHER = (
    "MATCH (n:Entity)-[:HAS_METHOD]->(m:Function) "
    "WHERE n.fqn = $fqn AND n.project_id = $pid "
    "RETURN m.fqn AS fqn, m.name AS name, m.signature AS signature, "
    "m.cyclomatic_complexity AS cyclomatic_complexity, "
    "m.cognitive_complexity AS cognitive_complexity, "
    "m.loc AS loc, m.params_count AS params_count "
    "ORDER BY m.name"
)


async def get_entity_detail(
    repo: Neo4jRepository, project_id: str, fqn: str,
) -> dict[str, Any]:
    """Get detailed information about a single entity."""
    # Step 1: fetch node props (needed to determine node_type for methods)
    node_rows = await repo.query(NODE_PROPS_CYPHER, fqn=fqn, pid=project_id)
    if not node_rows:
        return {}

    first = node_rows[0]
    node_type = str(first.get("node_type", ""))

    properties: dict[str, object] = {}
    node_data = first.get("n")
    if isinstance(node_data, dict):
        properties = {
            k: v for k, v in node_data.items()
            if k not in ("fqn", "name", "project_id")
        }

    # Step 2: fetch incoming, outgoing, and methods in parallel
    coros: list[Any] = [
        repo.query(INCOMING_CYPHER, fqn=fqn, pid=project_id),
        repo.query(OUTGOING_CYPHER, fqn=fqn, pid=project_id),
    ]
    if node_type == "Class":
        coros.append(repo.query(METHODS_CYPHER, fqn=fqn, pid=project_id))

    results = await asyncio.gather(*coros)
    in_rows = results[0]
    out_rows = results[1]
    meth_rows = results[2] if len(results) > 2 else []

    incoming = [
        {
            "fqn": r.get("fqn", ""),
            "name": ensure_display_name(
                r.get("name"), r.get("fqn", ""), r.get("node_type", ""),
            ),
            "node_type": r.get("node_type", ""),
            "rel_type": r.get("rel_type", ""),
        }
        for r in in_rows
    ]

    outgoing = [
        {
            "fqn": r.get("fqn", ""),
            "name": ensure_display_name(
                r.get("name"), r.get("fqn", ""), r.get("node_type", ""),
            ),
            "node_type": r.get("node_type", ""),
            "rel_type": r.get("rel_type", ""),
        }
        for r in out_rows
    ]

    methods: list[dict[str, Any]] = [
        {
            "fqn": r.get("fqn", ""),
            "name": r.get("name", ""),
            "signature": r.get("signature", ""),
            "cyclomatic_complexity": int_or_none(r.get("cyclomatic_complexity")),
            "cognitive_complexity": int_or_none(r.get("cognitive_complexity")),
            "loc": int_or_none(r.get("loc")),
            "params_count": int_or_none(r.get("params_count")),
        }
        for r in meth_rows
    ]

    return {
        "fqn": fqn,
        "name": extract_display_name(fqn, node_type),
        "node_type": node_type,
        "properties": properties,
        "incoming": incoming,
        "outgoing": outgoing,
        "methods": methods,
    }
