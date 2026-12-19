"""Compare external scans to the commits analyzed by the native quality run."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import project_scope_match

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


# Every QualityAssessment from one run carries the same JSON {scan_unit: commit}.
_HAS_HEADS = "AND q.analyzed_heads IS NOT NULL "
NATIVE_HEADS_CYPHER = (
    project_scope_match("q", "QualityAssessment") + _HAS_HEADS
    + "RETURN DISTINCT q.analyzed_heads AS analyzed_heads"
)
FINDING_HEADS_CYPHER = (
    project_scope_match("q", "QualityAssessment", project="$pids", operator="IN") + _HAS_HEADS
    + "RETURN DISTINCT q.project_id AS scope, q.analyzed_heads AS analyzed_heads"
)


def native_heads(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Return the commits when the native quality nodes agree on a single snapshot."""
    values = {str(row["analyzed_heads"]) for row in rows if row.get("analyzed_heads")}
    if len(values) != 1:
        return {}
    try:
        heads = json.loads(values.pop())
    except ValueError:
        return {}
    if not isinstance(heads, dict):
        return {}
    return {unit: sha for unit, sha in heads.items() if isinstance(sha, str) and sha}


def unit_current(revision: object, native_head: str | None) -> bool | None:
    """Return unknown when either the external scan or the native analysis has no commit."""
    if not revision or not native_head:
        return None
    return revision == native_head


async def finding_heads(
    repo: Neo4jRepository, findings: list[dict[str, Any]],
) -> dict[str, dict[str, str]]:
    """Read the native snapshots once for all lines with comparable scan revisions."""
    scopes = {row["origin_scope"] for row in findings if row.get("origin_scope") and row.get("revision")}
    if not scopes:
        return {}
    by_scope: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in await repo.query(FINDING_HEADS_CYPHER, pids=sorted(scopes)):
        by_scope[row["scope"]].append(row)
    return {scope: native_heads(rows) for scope, rows in by_scope.items()}


def finding_analysis(row: dict[str, Any], heads: dict[str, dict[str, str]]) -> dict[str, Any]:
    revision = row.get("revision") or None
    native_head = heads.get(row.get("origin_scope") or "", {}).get(row.get("scan_unit") or "")
    return {
        "revision": revision,
        "analyzed_at": row.get("analyzed_at") or None,
        "current": unit_current(revision, native_head),
    }
