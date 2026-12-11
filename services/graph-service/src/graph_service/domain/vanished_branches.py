"""Which branches a sweep reports vanished: those that left the clone on this pass, and those whose overlay
is still there to drop.

"Known to the graph and not in the report" is true of a branch on the pass that sees it go and on every
pass after, so the sweep used to re-mark it and drop its (empty) overlay every hour for ever — 92–97
branches of keycloak re-marked per pass, 1 200–1 850 overlays dropped an hour on the stand (2026-12-03,
`knowledge/note/826da93187954dc8a2d53ca016e86646`). A branch that left now carries ``gone = 'true'``
(written here, removed by `branches.UPSERT_BRANCHES` when it is reported again). It is vanished once;
after that only while its overlay still holds a node — the retry of a drop that did not happen.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ai_council_shared.branch_vocabulary import BRANCH_STATUS_DELETED, BRANCH_STATUS_MERGED
from ai_council_shared.overlays import branch_overlay_id

if TYPE_CHECKING:
    from graph_service.repository import GraphTransaction

#: Every branch that left gets the mark; only one that was not merged anywhere changes status — merged
#: beats deleted (ADR-061 §12). A branch that vanished having been merged somewhere ended the ordinary
#: way; one that vanished with nothing merged was abandoned. The difference decides whether its
#: knowledge stays in circulation, and this is the only moment both facts are on hand.
MARK_DELETED = """
// branches:mark-deleted
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id})
WHERE b.name IN $names
SET b.gone = 'true'
WITH b WHERE b.status <> $merged
OPTIONAL MATCH (b)-[m:MERGED_INTO]->(:Branch)
WITH b, count(m) AS merges
SET b.status = CASE WHEN merges > 0 THEN $merged ELSE $deleted END
RETURN count(b) AS marked, sum(CASE WHEN merges > 0 THEN 1 ELSE 0 END) AS as_merged
"""

#: The overlays, of those named, that still hold a node: one index seek each, one statement a pass.
OVERLAYS_STILL_HELD = """
// branches:overlays-still-held
UNWIND $overlays AS overlay
CALL (overlay) {
  MATCH (n:Entity {project_id: overlay})
  RETURN n LIMIT 1
}
RETURN DISTINCT overlay
"""


def is_gone(row: Mapping[str, Any] | None) -> bool:
    """Whether a branch as `branches:existing` read it has already left the clone."""
    return row is not None and str(row.get("gone") or "") == "true"


async def report_vanished(
    tx: GraphTransaction,
    *,
    project_id: str,
    repo_id: str,
    unreported: Sequence[str],
    existing: Mapping[str, Mapping[str, Any]],
) -> tuple[list[str], int]:
    """``(vanished, marked_deleted)``: the branches to treat as vanished this pass, and how many changed status.

    New departures are marked; earlier ones are offered again only while their overlay holds a node.
    """
    leaving = [name for name in unreported if not is_gone(existing.get(name))]
    marked = 0
    if leaving:
        rows = await tx.query(
            MARK_DELETED, project_id=project_id, repo_id=repo_id, names=leaving,
            merged=BRANCH_STATUS_MERGED, deleted=BRANCH_STATUS_DELETED,
        )
        marked = int(rows[0]["marked"]) if rows else 0
    left_before = {
        branch_overlay_id(project_id, repo_id, name): name
        for name in unreported if is_gone(existing.get(name))
    }
    held: list[str] = []
    if left_before:
        rows = await tx.query(OVERLAYS_STILL_HELD, overlays=sorted(left_before))
        held = [left_before[str(row["overlay"])] for row in rows]
    return sorted([*leaving, *held]), marked
