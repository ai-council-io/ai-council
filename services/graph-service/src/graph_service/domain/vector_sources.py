"""What each FQN a stored vector names is in the graph — for the vector index reconcile (ADR-191).

**What it does NOT do.** It never decides by difference against a listing. Each FQN is sought by
the ``Entity(fqn)`` index and answered from its OWN row, so an FQN the answer does not carry gets
no verdict and the reconcile keeps its point — the hazard that kept this reconcile unwritten was
exactly a partial live list deleting vectors nothing restores (`knowledge/decision/37779824…`). It
applies no visibility predicate — no branch scope, no draft owner, no project — because whether a
vector's source exists does not depend on who may see it: a reader's view hid 434 of 614 retired
entries from the curator's vector sweep (AF-274). And "retired" is decided for knowledge entries
only, by ``deleted_at``: an archived entry is live, because archiving is reversible and keeps its
reach, and no other node kind is soft-deleted.

Three verdicts per FQN:

* ``live`` — a node carries it and not every such node is a retired knowledge entry;
* ``retired`` — every node carrying it is a knowledge entry the graph soft-deleted — the rule the
  curator's orphaned-vector sweep used, moved here whole when the reconcile replaced it;
* ``absent`` — no node carries it, in any project, layer or label: the residue AF-274 named and
  left (an entry hard-deleted out of the graph, a project deleted before ADR-180).

Every graph node carries ``:Entity`` (ADR-180), so one index seek per FQN covers every kind.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    from graph_service.repository import Neo4jRepository

#: The most FQNs one request may carry. A reconcile page of vector-service's scroll is judged in
#: one request, so this bounds the page too; a request over it is refused, never cut — a cut
#: answer would read as "absent" for everything past the cut.
VECTOR_SOURCES_MAX = 5_000

#: One row per FQN asked — UNWIND keeps the row when the OPTIONAL MATCH finds nothing — with how
#: many nodes carry it and how many of those are retired knowledge entries.
VECTOR_SOURCES_CYPHER = (
    "UNWIND $fqns AS f "
    "OPTIONAL MATCH (n:Entity {fqn: f}) "
    "WITH f, collect(n) AS nodes "
    "RETURN f AS fqn, size(nodes) AS held, "
    "size([x IN nodes WHERE x:KnowledgeEntry AND x.deleted_at IS NOT NULL]) AS retired"
)

LIVE = "live"
RETIRED = "retired"
ABSENT = "absent"


def _verdict(row: dict[str, Any]) -> str:
    held, retired = int(row.get("held") or 0), int(row.get("retired") or 0)
    if held == 0:
        return ABSENT
    return RETIRED if retired == held else LIVE


async def vector_sources(repo: Neo4jRepository, fqns: Sequence[str]) -> dict[str, str]:
    """Each asked FQN's verdict — ``live``, ``retired`` or ``absent``; an FQN without a row of its
    own is left out. More than :data:`VECTOR_SOURCES_MAX` distinct FQNs is a ``ValueError``."""
    wanted = list(dict.fromkeys(fqn for fqn in fqns if fqn))
    if len(wanted) > VECTOR_SOURCES_MAX:
        msg = (
            f"{len(wanted)} FQNs in one request; at most {VECTOR_SOURCES_MAX} are answered whole "
            "— ask in pages"
        )
        raise ValueError(msg)
    if not wanted:
        return {}
    asked = set(wanted)
    rows = await repo.query(VECTOR_SOURCES_CYPHER, fqns=wanted)
    return {
        str(row["fqn"]): _verdict(row)
        for row in rows
        if row.get("fqn") in asked
    }
