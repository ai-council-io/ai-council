"""Architecture groups, violations, and patterns domain logic."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import project_scope_match

from graph_service.queries.helpers import (
    VIOLATIONS_CYPHER,
    float_or_zero,
    int_or_none,
    parse_evidence_list,
    parse_json_list,
)

if TYPE_CHECKING:
    from graph_service.repository import GraphQuery

GROUPS_CYPHER = (
    "MATCH (g:ArchGroup {project_id: $pid}) "
    "OPTIONAL MATCH (member)-[:BELONGS_TO]->(g) "
    "RETURN g.fqn AS fqn, g.name AS name, "
    "g.group_type AS group_type, g.layer_name AS layer_name, "
    "g.layer_level AS layer_order, g.style AS architecture_style, "
    "collect(DISTINCT member.fqn) AS members"
)

PATTERNS_CYPHER = (
    project_scope_match("dp", "DetectedPattern")
    + "AND coalesce(dp.is_test, 'false') <> 'true' "
    "OPTIONAL MATCH (entity)-[r:IMPLEMENTS_PATTERN]->(dp) "
    "RETURN dp.fqn AS fqn, dp.type AS pattern_type, "
    "dp.level AS level, dp.confidence AS confidence, "
    "collect(CASE WHEN entity IS NOT NULL "
    "THEN {fqn: entity.fqn, name: entity.name, role: r.role} "
    "ELSE NULL END) AS participants"
)

STYLE_CYPHER = (
    "MATCH (g:ArchGroup {project_id: $pid}) "
    "WHERE g.style IS NOT NULL AND g.style <> 'unclassified' "
    "RETURN g.style AS style, count(*) AS cnt "
    "ORDER BY cnt DESC LIMIT 1"
)

# Algorithmically-detected subsystems (Leiden community detection, ADR-008) — a
# different lens from the declared ArchGroups: they reveal the de-facto module
# boundaries, which may not match the package layout (architecture drift).
SUBSYSTEMS_CYPHER = (
    "MATCH (bc:BoundedContext {project_id: $pid}) "
    "WHERE bc.detected_by = 'community_detection' "
    "OPTIONAL MATCH (bc)-[:CONTAINS]->(member) "
    "RETURN bc.fqn AS fqn, bc.name AS name, "
    "collect(DISTINCT member.fqn) AS members "
    "ORDER BY bc.name"
)


def _filter_null_participants(participants: object) -> list[dict[str, Any]]:
    """Filter out null entries from collected participants."""
    if not isinstance(participants, list):
        return []
    return [p for p in participants if p is not None and isinstance(p, dict)]


def _clean_nullable(val: object) -> str | None:
    """Return None for 'null', empty, or 'unclassified' values."""
    if val in ("null", "", "unclassified", None):
        return None
    return str(val)


async def get_architecture(
    repo: GraphQuery, project_id: str,
) -> dict[str, Any]:
    """Get architecture groups, layer violations, and detected patterns."""
    groups_rows = await repo.query(GROUPS_CYPHER, pid=project_id)
    violations_rows = await repo.query(VIOLATIONS_CYPHER, pid=project_id)
    patterns_rows = await repo.query(PATTERNS_CYPHER, pid=project_id)
    style_rows = await repo.query(STYLE_CYPHER, pid=project_id)
    subsystems_rows = await repo.query(SUBSYSTEMS_CYPHER, pid=project_id)

    groups = []
    for row in groups_rows:
        members_raw = row.get("members", [])
        members = parse_json_list(members_raw)
        members = [str(m) for m in members if m and m != "null"]
        group_type = row.get("group_type", "layer")
        if not group_type or group_type == "null":
            group_type = "layer"
        groups.append({
            "fqn": row.get("fqn", ""),
            "name": row.get("name", ""),
            "group_type": group_type,
            "layer_name": _clean_nullable(row.get("layer_name")),
            "layer_order": int_or_none(row.get("layer_order")),
            "architecture_style": _clean_nullable(row.get("architecture_style")),
            "members": members,
        })
    groups.sort(key=lambda g: (g["layer_order"] is None, g["layer_order"] or 0))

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

    patterns = [
        {
            "fqn": r.get("fqn"),
            "pattern_type": r.get("pattern_type", ""),
            "level": r.get("level", "class"),
            "confidence": float_or_zero(r.get("confidence")),
            "participants": _filter_null_participants(r.get("participants")),
        }
        for r in patterns_rows
    ]

    arch_style = None
    if style_rows:
        raw_style = style_rows[0].get("style")
        if raw_style and raw_style != "null":
            arch_style = str(raw_style)

    subsystems = []
    for row in subsystems_rows:
        members = [
            str(m) for m in parse_json_list(row.get("members", []))
            if m and m != "null"
        ]
        subsystems.append({
            "fqn": row.get("fqn", ""),
            "name": row.get("name", ""),
            "members": members,
        })

    return {
        "groups": groups,
        "violations": violations,
        "patterns": patterns,
        "architecture_style": arch_style,
        "subsystems": subsystems,
    }


async def get_patterns(
    repo: GraphQuery, project_id: str,
) -> list[dict[str, Any]]:
    """Get detected design patterns with participants."""
    rows = await repo.query(PATTERNS_CYPHER, pid=project_id)
    return [
        {
            "fqn": r.get("fqn"),
            "pattern_type": r.get("pattern_type", ""),
            "level": r.get("level", "class"),
            "confidence": float_or_zero(r.get("confidence")),
            "participants": _filter_null_participants(r.get("participants")),
        }
        for r in rows
    ]
