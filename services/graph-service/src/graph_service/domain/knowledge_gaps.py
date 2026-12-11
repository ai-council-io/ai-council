"""Which important entities nothing documents — and why it must count correctly.

The orchestrator asks this before it decides what an agent should be told to
write about. It ran its own Cypher through the generic `Query` RPC, and that
query counted `(:KnowledgeEntry)-[:DOCUMENTS]->` hits with **no visibility
predicate**: an entity documented only by an entry its author had deleted, by an
unadopted provisional draft, or by somebody else's private one read as *covered*
and dropped off the list.

That is worse than the usual shape of this defect. Elsewhere a missing predicate
shows a reader something they should not see; here it makes the product stay
SILENT about a gap it can see — the failure nobody notices, because an absent
suggestion looks exactly like a project that is well documented.

So the count runs under the same predicate delivery uses, and the caller's
identity comes in with the request. Fail-closed on an empty `caller_user_id`
(non-drafts only) is the right default for a scheduled sweep: a machine path
must never widen what counts as documented.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.graph_labels import node_type_expr

from graph_service.domain import visibility
from graph_service.domain.branches import BranchStore
from graph_service.domain.drafts import delivery_visibility_filter

__all__ = ["MIN_IMPORTANCE", "find_knowledge_gaps"]

#: Inbound DEPENDS_ON/IMPORTS/CALLS edges an entity needs before its being
#: undocumented is worth an agent's time.
MIN_IMPORTANCE = 3

_DEFAULT_LIMIT = 50

_KNOWLEDGE_FILTER = delivery_visibility_filter("k")

#: Where the entry-selecting predicate goes. A named slot rather than a position,
#: so a later edit to the query cannot move the splice without moving this too.
_KNOWLEDGE_WHERE_SLOT = "__KNOWLEDGE_WHERE__"


def _find_gaps_cypher(branch_predicate: str) -> str:
    """The query, with branch scope spliced onto the clause that selects ENTRIES.

    A builder rather than a constant because the predicate cannot go just anywhere:
    this query carries four `WHERE`s, and the last one before `RETURN` filters
    `knowledge_count = 0`. Appending there — the shape `_with_branch_scope` uses for
    the two single-`WHERE` context queries — would narrow the COUNT CHECK instead of
    the entries, i.e. it would compile, run, and answer wrongly.
    """
    where = _KNOWLEDGE_FILTER + (f" AND {branch_predicate}" if branch_predicate else "")
    # `str.replace`, not `str.format`: the query contains literal Cypher braces
    # (`{project_id: $pid}`) and formatting would read them as replacement fields.
    return _FIND_GAPS_TEMPLATE.replace(_KNOWLEDGE_WHERE_SLOT, where)


# `:Entity` narrows nothing — every node carries it — and lets the planner seek
# `Entity(project_id)` instead of walking the whole store (an AllNodesScan until 2026-09-21,
# `test_no_lookup_by_project_scans_the_graph_neo4j`). The type is read through `node_type_expr`:
# `labels(n)[0]` answered the marker `Entity` on 63 608 of 63 608 rows of this report.
_FIND_GAPS_TEMPLATE = (
    "MATCH (n:Entity) "
    "WHERE n.project_id = $pid "
    "  AND NOT n:KnowledgeEntry "
    "  AND NOT n:Convention "
    "  AND NOT n:File "
    "WITH n "
    "OPTIONAL MATCH (other)-[r:DEPENDS_ON|IMPORTS|CALLS]->(n) "
    "WHERE other.project_id = $pid "
    "WITH n, count(r) AS importance "
    "WHERE importance >= toInteger($min_importance) "
    "OPTIONAL MATCH (n)<-[:DOCUMENTS]-(k:KnowledgeEntry {project_id: $pid}) "
    f"WHERE {_KNOWLEDGE_WHERE_SLOT} "
    "WITH n, importance, count(k) AS knowledge_count "
    "WHERE knowledge_count = 0 "
    f"RETURN n.fqn AS fqn, n.name AS name, {node_type_expr('n')} AS node_type, importance "
    "ORDER BY importance DESC "
    "LIMIT toInteger($limit)"
)


async def find_knowledge_gaps(
    repo: BranchStore,
    project_id: str,
    *,
    min_importance: int = MIN_IMPORTANCE,
    limit: int = _DEFAULT_LIMIT,
    caller_user_id: str = "",
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
) -> dict[str, Any]:
    """High-importance entities that no VISIBLE knowledge entry documents.

    "Visible" is five predicates, not four. Until 2026-08-24 this read applied the
    four in `delivery_visibility_filter` and not branch scope — so an entity
    documented only on a feature branch was reported as a gap to a reader on the base
    line, and one documented on the base was hidden from nobody. ADR-078 already knew
    the shape: *"a query without a predicate does not return less — it returns a falsehood"*,
    and this function is where that costs most, because a gap report is read as
    "nobody has written this down" and acted on by writing it again.

    The omission was not a forgotten call site: `FindKnowledgeGapsRequest` had no
    branch field, so no caller could have passed one.
    """
    scope = await visibility.scope_for_read(
        repo, project_id=project_id, line=line, apply_branch_scope=apply_branch_scope,
    )
    rows = await repo.query(
        _find_gaps_cypher(scope.predicate if scope.filtered else ""),
        pid=project_id,
        min_importance=str(max(0, min_importance)),
        limit=str(max(1, limit)),
        uid=caller_user_id,
        **scope.params(),
    )
    gaps = [
        {
            "fqn": str(row.get("fqn") or ""),
            "name": str(row.get("name") or ""),
            "node_type": str(row.get("node_type") or ""),
            "importance": int(row.get("importance") or 0),
        }
        for row in rows
        if row.get("fqn")
    ]
    return {"gaps": gaps}
