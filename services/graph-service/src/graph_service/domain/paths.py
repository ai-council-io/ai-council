"""Directed path finding between two entities, with tests allowed as explicit endpoints.

Uses Neo4j's native ``shortestPath`` (available on Community Edition, no GDS), so
an analyst / agent can trace the dependency-or-call chain between two entities
instead of walking imports by hand. Each edge on the path carries its type,
direction, and provenance (EXTRACTED / INFERRED) so the consumer knows which
links are ground truth.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import specific_label

from graph_service.domain.call_coverage import coverage_of
from graph_service.domain.fqn import resolve_fqn

if TYPE_CHECKING:
    from graph_service.repository import GraphQuery

# Relationship types traversable when connecting two entities. Whitelisted so the
# type list can be inlined into the Cypher pattern without injection risk.
_DEFAULT_RELS: tuple[str, ...] = (
    "DEPENDS_ON", "IMPORTS", "CALLS", "USES_TYPE",
    "INHERITS", "IMPLEMENTS", "CONTAINS", "DEFINES",
)
_VALID_RELS: frozenset[str] = frozenset(_DEFAULT_RELS)

_MAX_DEPTH_CEILING = 15


def _shortest_path_cypher(rel_pattern: str, depth: int) -> str:
    # Cypher requires literal relationship types and depth here. The caller whitelists
    # the types and clamps the depth before interpolation.
    return f"""
    MATCH (a:Entity {{fqn: $src, project_id: $pid}}), (b:Entity {{fqn: $dst, project_id: $pid}})
    MATCH p = shortestPath((a)-[:{rel_pattern}*..{depth}]->(b))
    WHERE all(n IN nodes(p) WHERE n = a OR n = b
        OR coalesce(toLower(toString(n.is_test)), 'false') <> 'true')
    RETURN
      [n IN nodes(p) | {{
        fqn: n.fqn, name: coalesce(n.name, n.fqn), labels: labels(n)
      }}] AS nodes,
      [r IN relationships(p) | {{
        type: type(r), source: startNode(r).fqn, target: endNode(r).fqn,
        provenance: r.provenance, confidence: r.confidence
      }}] AS edges,
      length(p) AS length
    """


async def find_path(
    repo: GraphQuery,
    project_id: str,
    from_fqn: str,
    to_fqn: str,
    rels: list[str] | None = None,
    max_depth: int = 8,
) -> dict[str, Any]:
    """Return the shortest directed path, excluding intermediate test nodes.

    Args:
        from_fqn / to_fqn: entity FQNs (partial FQNs are resolved).
        rels: relationship types to traverse (default: all of ``_DEFAULT_RELS``);
            unknown types are dropped.
        max_depth: variable-length upper bound (clamped to ``_MAX_DEPTH_CEILING``).

    Returns a dict with ``found``, ``length``, ``nodes`` (ordered) and ``edges``
    (each with type / source / target / provenance / confidence), and ``call_coverage`` for the
    languages of both ends (ADR-158): "no path" over CALLS is not "no call chain" where call edges
    are not built.
    """
    src = await resolve_fqn(from_fqn, project_id, repo)
    dst = await resolve_fqn(to_fqn, project_id, repo)

    selected = [r for r in (rels or _DEFAULT_RELS) if r in _VALID_RELS] or list(_DEFAULT_RELS)
    rel_pattern = "|".join(selected)
    depth = max(1, min(int(max_depth or 8), _MAX_DEPTH_CEILING))

    rows = await repo.query(_shortest_path_cypher(rel_pattern, depth), src=src, dst=dst, pid=project_id)
    coverage = await coverage_of(repo, project_id, [src, dst])
    if not rows:
        return {
            "from_fqn": src, "to_fqn": dst, "found": False,
            "reason": "no path within depth "
                      f"{depth} over {', '.join(selected)}",
            "call_coverage": coverage,
        }

    row = rows[0]
    return {
        "from_fqn": src,
        "to_fqn": dst,
        "found": True,
        "length": int(row.get("length") or 0),
        "nodes": _clean_nodes(row.get("nodes") or []),
        "edges": _clean_edges(row.get("edges") or []),
        "call_coverage": coverage,
    }


def _clean_nodes(nodes: list[dict]) -> list[dict]:
    """Strip marker labels so the consumer sees the meaningful node type."""
    return [
        {
            "fqn": node.get("fqn", ""),
            "name": node.get("name", ""),
            "type": specific_label(node.get("labels") or []) or "Entity",
        }
        for node in nodes
    ]


def _clean_edges(edges: list[dict]) -> list[dict]:
    """Normalize edge rows, defaulting provenance for older un-stamped edges."""
    cleaned: list[dict] = []
    for edge in edges:
        cleaned.append({
            "type": edge.get("type", ""),
            "source": edge.get("source", ""),
            "target": edge.get("target", ""),
            "provenance": edge.get("provenance") or "INFERRED",
            "confidence": edge.get("confidence"),
        })
    return cleaned
