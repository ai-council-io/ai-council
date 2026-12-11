"""Pruning a branch overlay down to what still differs from its base (``FinishOverlayRecompute``).

Moved out of ``anchors`` when the prune was batched (2026-12-03): the module had reached the size
limit, and the prune shares nothing with anchoring but the store.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ai_council_shared.overlays import authored_overlay_predicate

from graph_service.domain.project_purge import DEFAULT_BATCH_SIZE, EDGE_BATCH_SIZE

if TYPE_CHECKING:
    from graph_service.domain.anchors import AnchorStore

logger = logging.getLogger(__name__)


#: The nodes the path pass removes: files that no longer differ. One spelling of the predicate
#: for the edge and the node batches below, so the two cannot disagree about which nodes go.
_PRUNABLE_BY_PATH = f"""
MATCH (n:Entity {{project_id: $overlay}})
WITH n, coalesce(n.file_path, n.path, '') AS path
WHERE path <> ''
  AND NOT path IN $keep
  AND coalesce(n.overlay_stub, '') <> 'true'
  // An AUTHORED node's path is not evidence either (ADR-171): `$keep` is the branch's
  // difference from the base's TIP, and a review measures the branch's own change from
  // where it left the base. On a merged branch they disagree on every file.
  AND NOT {authored_overlay_predicate("n")}
"""

#: The path pass in transactions of a bounded size: the relationships first, `EDGE_BATCH_SIZE`
#: at a time, then the nodes. A branch merged back or reverted no longer differs at all, and its
#: whole overlay went in one `DETACH DELETE` — over `dbms.memory.transaction.total.max` for an
#: overlay of a few hundred thousand edges (the purge's own defect, b62a83cd, on this road).
#: `:Entity` is on every node, so it narrows nothing; it lets the planner seek
#: `Entity(project_id)` instead of walking the whole store on every recompute
#: (test_no_lookup_by_project_scans_the_graph_neo4j).
PRUNE_OVERLAY_BY_PATH_EDGES = f"""
// overlay:prune-by-path-edges
{_PRUNABLE_BY_PATH}
MATCH (n)-[r]-()
WITH DISTINCT r LIMIT $edge_batch_size
DELETE r
RETURN count(r) AS deleted
"""

PRUNE_OVERLAY_BY_PATH = f"""
// overlay:prune-by-path
{_PRUNABLE_BY_PATH}
WITH n LIMIT $batch_size
DETACH DELETE n
RETURN count(n) AS pruned
"""

PRUNE_OVERLAY_ORPHANS = f"""
// overlay:prune-orphans
MATCH (n:Entity {{project_id: $overlay}})
WITH n, coalesce(n.file_path, n.path, '') AS path
// Only nodes that had no standing of their own: a stub (kept solely to give an
// edge an end) and a pathless node (a package, there because its modules were).
// A path-bearing node that survived the first pass belongs to a file that still
// differs — edges or not. A standalone changed file is ordinary, and deleting
// it here would remove exactly what the overlay exists to hold.
//
// An AUTHORED node is the case that criterion gets wrong: somebody wrote a
// judgement about the branch, and losing its last place is that judgement's
// news rather than evidence it was rubbish. Edge-lessness cannot tell the two
// apart, so the authored node says which it is.
WHERE (coalesce(n.overlay_stub, '') = 'true' OR path = '')
  AND NOT {authored_overlay_predicate("n")}
  AND NOT (n)--()
WITH n LIMIT $batch_size
DETACH DELETE n
RETURN count(n) AS pruned
"""


async def _drain(store: AnchorStore, cypher: str, counted: str, **params: Any) -> int:  # noqa: ANN401
    """Run a batch statement until it deletes nothing; the total it deleted."""
    total = 0
    while True:
        rows = await store.query(cypher, **params)
        done = int(rows[0][counted]) if rows else 0
        if not done:
            return total
        total += done


async def prune_overlay(
    store: AnchorStore, *, overlay_id: str, keep_paths: list[str],
) -> dict[str, int]:
    """Drop what an overlay describes that no longer differs from the base.

    A file changed on a branch and then reverted must LEAVE the overlay. Without
    this an overlay only ever grows, and every recompute leaves behind a
    description of a change that no longer exists — the overlay slowly becomes
    a record of everything the branch ever touched rather than of what it
    currently differs by.

    Two passes, and the second is not tidying:

    * by path — nodes belonging to files that are no longer different;
    * then anything left with no relationships at all. A package node exists in
      an overlay because one of its modules differed; once the modules are gone
      it describes nothing. Stubs (B4.1.c) go the same way — one is kept solely
      so an edge has an end, so an edge-less stub is by definition rubbish.

    Stubs are exempt from the path pass: their path is the BASE file's, which is
    of course not in the diff, and pruning them there would cut the far end off
    every cross-boundary edge the overlay legitimately holds.

    **Authored nodes are exempt from BOTH passes** (:func:`ai_council_shared.overlays.
    authored_overlay_props`, ADR-171). Both passes judge a node by the overlay's own
    measure — does its file differ from the base's tip, does it have edges — and both are
    right about the code nodes derived from that difference. An authored node is not
    derived from it: a review's verdicts and findings are about the branch's change as the
    REVIEW measured it, from where the branch left its base (ADR-169). On a merged branch
    every reviewed file matches the base's tip and is still the change the review judged,
    so the path pass took every verdict and finding of such a line and left its state
    reading "covered" over nothing (PROJ-10387, 2026-09-27: `pruned: 25 by path`). A review
    finding's place is a property of the finding, so there was no separate place to take
    instead. Authored nodes go with the LINE — the teardown of a vanished branch, the age
    sweep of one nobody can observe — and when their author retires them: review-service
    retires what left the line's change on its own measure (`graph_writer.py`).

    An empty ``keep_paths`` prunes everything path-bearing, which is correct —
    it means the branch no longer differs from the base at all — and is exactly
    why the caller must pass the CURRENT diff rather than an empty list on
    failure to compute one.
    """
    keep = list(keep_paths)
    await _drain(store, PRUNE_OVERLAY_BY_PATH_EDGES, "deleted",
                 overlay=overlay_id, keep=keep, edge_batch_size=EDGE_BATCH_SIZE)
    by_path = await _drain(store, PRUNE_OVERLAY_BY_PATH, "pruned",
                           overlay=overlay_id, keep=keep, batch_size=DEFAULT_BATCH_SIZE)
    orphans = await _drain(store, PRUNE_OVERLAY_ORPHANS, "pruned",
                           overlay=overlay_id, batch_size=DEFAULT_BATCH_SIZE)

    if by_path or orphans:
        logger.info(
            "overlay %s pruned: %d by path, %d orphaned",
            overlay_id, by_path, orphans,
        )
    return {"by_path": by_path, "orphans": orphans}
