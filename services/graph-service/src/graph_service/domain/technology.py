"""The detected technology stack, read once instead of twice (ADR-078).

This projection existed in two services, spelled out identically: api-gateway's
`/technologies` route drew the stack panel from it, and rag-service's
`stack_guidance` answered `get_stack_guidance` from its own copy of the same
Cypher. Neither was wrong; the problem is that a change to `:Technology` — a new
property, a renamed category, a confidence that stops being a string — has to be
found in two repositories by someone who remembers the second one exists.

The category→field mapping deliberately stays with its callers. It is a
presentation contract (`StackSummary` field names on one side, guidance grouping
on the other), and folding it in here would make the graph's owner responsible
for how two unrelated surfaces happen to lay out their answers.
"""

from __future__ import annotations

from typing import Any

from graph_service.repository import GraphQuery

__all__ = ["get_technologies"]

_TECHNOLOGIES_CYPHER = (
    "MATCH (t:Technology {project_id: $pid}) "
    "RETURN t.name AS name, "
    "       t.display_name AS display_name, "
    "       t.category AS category, "
    "       t.version AS version, "
    "       t.confidence AS confidence, "
    "       t.evidence AS evidence "
    "ORDER BY t.category, t.confidence DESC, t.name"
)


async def get_technologies(
    repo: GraphQuery, project_id: str,
) -> dict[str, Any]:
    """Every detected technology, by category then descending confidence."""
    rows = await repo.query(_TECHNOLOGIES_CYPHER, pid=project_id)
    return {"technologies": rows}
