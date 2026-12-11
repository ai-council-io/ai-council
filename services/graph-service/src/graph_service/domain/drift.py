"""Drift detection domain logic."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graph_service.queries.helpers import (
    VIOLATIONS_CYPHER,
    int_or_none,
    int_or_zero,
    parse_evidence_list,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

ALLOWED_CYPHER = (
    "MATCH (a:ArchGroup {project_id: $pid})-[:ALLOWED_DEPENDENCY]->"
    "(b:ArchGroup {project_id: $pid}) "
    "RETURN a.name AS source_group, b.name AS target_group"
)

GROUPS_COUNT_CYPHER = (
    "MATCH (g:ArchGroup {project_id: $pid}) "
    "RETURN count(g) AS total"
)


async def get_drift(repo: Neo4jRepository, project_id: str) -> dict[str, Any]:
    """Get drift detection: violations, allowed dependencies, and stats."""
    violations_rows = await repo.query(VIOLATIONS_CYPHER, pid=project_id)
    allowed_rows = await repo.query(ALLOWED_CYPHER, pid=project_id)
    groups_rows = await repo.query(GROUPS_COUNT_CYPHER, pid=project_id)

    violations = [
        {
            "source_group": r.get("source_group", ""),
            "target_group": r.get("target_group", ""),
            "source_layer": int_or_none(r.get("source_layer")),
            "target_layer": int_or_none(r.get("target_layer")),
            "evidence": parse_evidence_list(r.get("evidence")),
        }
        for r in violations_rows
    ]

    allowed = [
        {
            "source_group": r.get("source_group", ""),
            "target_group": r.get("target_group", ""),
        }
        for r in allowed_rows
    ]

    total_groups = int_or_zero(
        groups_rows[0].get("total") if groups_rows else None,
    )
    total_allowed = len(allowed)
    total_violations = len(violations)
    total_deps = total_allowed + total_violations
    compliance = (
        (total_allowed / total_deps * 100.0) if total_deps > 0 else 100.0
    )

    return {
        "violations": violations,
        "allowed": allowed,
        "stats": {
            "total_groups": total_groups,
            "total_allowed": total_allowed,
            "total_violations": total_violations,
            "compliance_percentage": round(compliance, 1),
        },
    }
