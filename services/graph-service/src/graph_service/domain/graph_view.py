"""Graph visualization data builder domain logic.

Two views, one row shape
------------------------
The whole-project view and the ego view ("show me what is around THIS entity")
answer different questions, but they render into the same picture, so both
produce the same rows — ``a_*`` / ``b_*`` / ``rel_type`` / ``weight`` — and
share :func:`_graph_from_rows`. That is not tidiness: when the two had separate
mappers, the ego branch drifted into returning something the renderer could not
draw and nobody noticed, because a graph with no edges still looks like a graph
that is merely sparse.

What the ego view used to do (AF-98)
------------------------------------
It called ``repo.traverse``, whose Cypher was ``RETURN path``. The mapper then
read ``row["fqn"]`` and ``row["label"]`` off a row whose only key was ``path``,
so **every node came back with an empty id, an empty label and no type**, and
``edges`` was hard-coded to ``[]``. Both surfaces that reach this branch — the
UI's "show in graph" from an entity and from a DSM cell, and the MCP tool
``get_dependency_graph(start_fqn=...)`` — have therefore been drawing an
unusable picture for as long as the branch existed.

The traversal was also **unscoped**: ``MATCH (start:Entity {fqn: $fqn})`` named
no ``project_id``, so an FQN shared by two projects walked into whichever one
Neo4j reached first. The query below scopes every node on the path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import project_scope_match

from graph_service.domain.call_coverage import coverage_of, coverage_of_project
from graph_service.domain.fqn import resolve_fqn
from graph_service.queries.helpers import NT_A, NT_B

if TYPE_CHECKING:
    from graph_service.repository import GraphQuery

LEVEL_TO_LABEL: dict[str, list[str]] = {
    # Marker labels collapse the per-language package/module labels — see
    # graph_service.labels (CodePackage / CodeModule).
    "package": ["CodePackage"],
    "module": ["CodeModule"],
    "class": ["Class"],
    "function": ["Function"],
}

LEVEL_TO_EDGES: dict[str, list[str]] = {
    "package": ["DEPENDS_ON"],
    "module": ["IMPORTS"],
    "class": ["IMPORTS", "CALLS", "INHERITS"],
    "function": ["CALLS"],
}

#: Rows returned by either view, before de-duplication into nodes and edges.
#: One place so the two queries cannot disagree about what a row is.
_ROW_PROJECTION = (
    f"a.fqn AS a_fqn, a.name AS a_name, {NT_A} AS a_type, "
    f"b.fqn AS b_fqn, b.name AS b_name, {NT_B} AS b_type, "
    "type(r) AS rel_type, COALESCE(r.weight, 1) AS weight"
)

#: Edge cap for one view. Shared by both branches so an ego graph cannot quietly
#: be the one that returns ten thousand rows into a canvas.
_MAX_EDGES = 500


def _project_graph_cypher(level: str, include_tests: bool) -> str:
    """The whole-project view at one level: its edges between nodes of that level's labels.

    `a` is found through `Entity(project_id)` and the level's labels are a test on the rows found
    there: a label has no index on `project_id`, so `(a:Class)` narrowed by project read every Class
    of every project (knowledge/note/a517d71ff0434151af5df6c46c42b417).
    """
    edge_match = "|".join(LEVEL_TO_EDGES.get(level, ["DEPENDS_ON"]))
    label_match = " OR ".join(f"a:{lbl}" for lbl in LEVEL_TO_LABEL.get(level, ["CodePackage"]))
    test_filter = (
        "" if include_tests
        else "WHERE coalesce(a.is_test, 'false') <> 'true' "
             "AND coalesce(b.is_test, 'false') <> 'true' "
    )
    return (
        project_scope_match("a", None) + f"AND ({label_match}) "
        f"MATCH (a)-[r:{edge_match}]->(b) "
        f"{test_filter}"
        f"RETURN {_ROW_PROJECTION} LIMIT {_MAX_EDGES}"
    )


def _neighbourhood_cypher(edge_match: str, depth: int, include_tests: bool) -> str:
    """The ego graph of one entity, reached by fqn through `:Entity`.

    The label is what lets the planner SEEK the start node; unlabelled, it walked every node
    in the store to find one (measured as AllNodesScan on production, 2026-09-15). Every node
    carries `:Entity`, so the label narrows nothing.
    """
    test_filter = (
        "" if include_tests
        else " AND coalesce(n.is_test, 'false') <> 'true'"
    )
    return (
        f"MATCH path = (start:Entity {{fqn: $fqn, project_id: $pid}})"
        f"-[:{edge_match}*1..{int(depth)}]-(other) "
        f"WHERE all(n IN nodes(path) WHERE n.project_id = $pid{test_filter}) "
        # One row per RELATIONSHIP rather than per path: a node three hops out
        # is reached by many paths, and without DISTINCT the same edge is
        # emitted once per path that crosses it.
        "UNWIND relationships(path) AS r "
        "WITH DISTINCT r, startNode(r) AS a, endNode(r) AS b "
        f"RETURN {_ROW_PROJECTION} LIMIT {_MAX_EDGES}"
    )


async def get_project_graph(
    repo: GraphQuery,
    project_id: str,
    level: str = "package",
    depth: int = 2,
    start_fqn: str | None = None,
    include_tests: bool = False,
) -> dict[str, Any]:
    """Get graph data for visualization.

    Test-source nodes (``is_test`` marked at analysis time, M6) are
    excluded unless ``include_tests`` — fixtures under tests/ otherwise
    dominate the architecture view.

    A level that reads CALLS also returns ``call_coverage``: what a missing call edge means for
    the languages shown (ADR-158). Empty at a level that reads no calls, never absent.
    """
    edge_types = LEVEL_TO_EDGES.get(level, ["DEPENDS_ON"])

    if start_fqn:
        resolved_fqn = await resolve_fqn(
            start_fqn, project_id, repo, prefer_production_packages=level == "package" and not include_tests,
        )
        graph = await _ego_graph(
            repo, project_id, resolved_fqn, "|".join(edge_types), depth,
            include_tests=include_tests,
        )
        # Name the centre, because the CALLER cannot work it out. `resolve_fqn`
        # exists precisely so a caller may pass a shortened FQN — and the nodes
        # come back carrying the canonical, project-prefixed one. A renderer
        # comparing its own argument against those strings never matches, so
        # "the entity you asked about" and "some node" look identical on the
        # canvas. Measured on the live stand: the UI asked for
        # `python_package/ai-council.graph_service`, got 59 nodes whose fqns all
        # began `a1000000-…::`, and could not mark one of them.
        graph["start_fqn"] = resolved_fqn
        graph["call_coverage"] = (
            await coverage_of(repo, project_id, [resolved_fqn, *(node["fqn"] for node in graph["nodes"])])
            if "CALLS" in edge_types else []
        )
        return graph

    rows = await repo.query(_project_graph_cypher(level, include_tests), pid=project_id)
    graph = _graph_from_rows(rows)
    # The whole-project view has no centre. Empty rather than absent, so a
    # reader can tell "not focused" from "this build does not report it".
    graph["start_fqn"] = ""
    # The project's languages, not the view's nodes: a language whose analysis builds no call
    # edges contributes no node here, and is exactly the one the note is for.
    graph["call_coverage"] = await coverage_of_project(repo, project_id) if "CALLS" in edge_types else []
    return graph


async def _ego_graph(
    repo: GraphQuery,
    project_id: str,
    fqn: str,
    edge_match: str,
    depth: int,
    *,
    include_tests: bool,
) -> dict[str, Any]:
    """The neighbourhood of one entity, as nodes AND edges.

    Undirected on purpose: "what is around this" includes what depends on it.
    A directed walk would answer a question the two entry points (an entity
    panel, a DSM cell) are not asking, and would make half the neighbours
    invisible depending on which way the arrow happens to point.

    The start node is fetched separately so an entity with no edges at this
    level renders as itself rather than as an empty canvas — "nothing depends on
    this" and "this does not exist" must not look the same.
    """
    rows = await repo.query(
        _neighbourhood_cypher(edge_match, depth, include_tests), pid=project_id, fqn=fqn,
    )
    graph = _graph_from_rows(rows)

    if not any(node["fqn"] == fqn for node in graph["nodes"]):
        start_rows = await repo.query(
            "MATCH (a:Entity {fqn: $fqn, project_id: $pid}) "
            f"RETURN a.fqn AS a_fqn, a.name AS a_name, {NT_A} AS a_type LIMIT 1",
            pid=project_id,
            fqn=fqn,
        )
        for row in start_rows:
            graph["nodes"].insert(0, _node(row, "a"))
    return graph


def _node(row: dict[str, Any], side: str) -> dict[str, Any]:
    fqn = row.get(f"{side}_fqn", "") or ""
    name = row.get(f"{side}_name", "") or str(fqn).rsplit(".", 1)[-1]
    return {
        "id": fqn,
        "fqn": fqn,
        "label": name,
        "node_type": row.get(f"{side}_type", ""),
        "properties": {},
    }


def _graph_from_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold edge rows into the renderer's ``{nodes, edges}`` shape."""
    nodes_map: dict[str, dict[str, Any]] = {}
    edges_list: list[dict[str, Any]] = []

    for row in rows:
        a_fqn = row.get("a_fqn", "")
        b_fqn = row.get("b_fqn", "")
        try:
            weight = float(row.get("weight", 1))
        except (ValueError, TypeError):
            weight = 1.0

        if a_fqn and a_fqn not in nodes_map:
            nodes_map[a_fqn] = _node(row, "a")
        if b_fqn and b_fqn not in nodes_map:
            nodes_map[b_fqn] = _node(row, "b")
        if a_fqn and b_fqn:
            edges_list.append({
                "source": a_fqn,
                "target": b_fqn,
                "edge_type": row.get("rel_type", "DEPENDS_ON"),
                "weight": weight,
            })

    return {
        "nodes": list(nodes_map.values()),
        "edges": edges_list,
    }
