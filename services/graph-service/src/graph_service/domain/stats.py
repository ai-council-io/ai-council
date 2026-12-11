"""Project graph statistics domain logic."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graph_service.queries.helpers import NT_N

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

# Every read below that finds the project's nodes names `:Entity`. Every node carries it (see
# `ai_council_shared.graph_labels.ENTITY_MARKER`), so it narrows nothing — and it is what lets
# the planner seek `Entity(project_id)` instead of walking the store. Without it these ran as an
# AllNodesScan and a scan of every relationship: 5.3 M / 9.8 M / 5.3 M db hits and ~33 s per
# request on a 2.6 M-node store, measured 2026-09-21 (`test_no_lookup_by_project_scans_the_graph_neo4j`).
NODE_COUNT_CYPHER = (
    "MATCH (n:Entity) WHERE n.project_id = $pid "
    f"RETURN {NT_N} AS label, count(n) AS cnt"
)

# Reached FROM the project's own nodes, so the relationship store is never walked whole; the
# start node is the one `startNode(r)` used to name.
EDGE_COUNT_CYPHER = (
    "MATCH (n:Entity)-[r]->() WHERE n.project_id = $pid "
    "RETURN type(r) AS edge_type, count(r) AS cnt"
)

# Sum of `loc` across every node carrying it (Class/Function/Method/Module).
# `toInteger` is defensive — analysis writers occasionally store strings.
TOTAL_LOC_CYPHER = (
    "MATCH (n:Entity) WHERE n.project_id = $pid AND n.loc IS NOT NULL "
    "RETURN coalesce(sum(toInteger(n.loc)), 0) AS total_loc"
)

# Unified "issues that matter" for the dashboard tile (source-first, ADR-040):
# native ``:ArchSmell`` AND external ``:Finding``, counted once each (a node
# matched by the OR is still one node). ``critical`` is now included — native L8
# never emits it (its ladder tops out at ``high``), so adding it does NOT change
# native-only projects, it only surfaces external CRITICAL findings
# (vulnerabilities) that would otherwise be invisible here. ``low`` stays
# excluded as noise. Optionality: with no external source there are no
# ``:Finding`` nodes, so this reduces to the old native ``high``/``medium`` count.
MAJOR_SMELLS_CYPHER = (
    # `:Entity` is the index key (ADR-117); the label disjunction alone planned as a union scan of
    # every smell and finding in the store.
    "MATCH (n:Entity {project_id: $pid}) WHERE (n:ArchSmell OR n:Finding) "
    "AND toLower(coalesce(n.severity, 'medium')) IN ['critical', 'high', 'medium'] "
    "RETURN count(n) AS major_smells"
)


async def get_stats(repo: Neo4jRepository, project_id: str) -> dict[str, Any]:
    """Get project graph statistics (node/edge counts + LOC + major smells)."""
    node_rows = await repo.query(NODE_COUNT_CYPHER, pid=project_id)
    edge_rows = await repo.query(EDGE_COUNT_CYPHER, pid=project_id)
    loc_rows = await repo.query(TOTAL_LOC_CYPHER, pid=project_id)
    smell_rows = await repo.query(MAJOR_SMELLS_CYPHER, pid=project_id)

    nodes_by_type: dict[str, int] = {}
    total_nodes = 0
    for row in node_rows:
        label = str(row.get("label", "Unknown"))
        cnt = int(row.get("cnt", 0))
        nodes_by_type[label] = cnt
        total_nodes += cnt

    edges_by_type: dict[str, int] = {}
    total_edges = 0
    for row in edge_rows:
        edge_type = str(row.get("edge_type", "Unknown"))
        cnt = int(row.get("cnt", 0))
        edges_by_type[edge_type] = cnt
        total_edges += cnt

    total_loc = int(loc_rows[0].get("total_loc", 0)) if loc_rows else 0
    major_smells = int(smell_rows[0].get("major_smells", 0)) if smell_rows else 0

    return {
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "nodes_by_type": nodes_by_type,
        "edges_by_type": edges_by_type,
        "total_loc": total_loc,
        "major_smells": major_smells,
    }
