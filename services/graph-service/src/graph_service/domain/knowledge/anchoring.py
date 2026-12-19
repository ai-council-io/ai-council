"""Where a newly written entry is placed among the branches.

`_anchor_new_entry` anchors an entry on the branches its writer names (or the defaults);
`_place_revived_entry` measures the placement afresh for an entry a write brought back from
deletion, or for a held entry a write from an established line resolves (`settle_placement` then
lifts the hold); `_anchor_an_orphaned_draft` gives a draft that lost its anchors a place again. The
branch rules themselves live in `graph_service.domain.anchors`; the writer that calls these lives in
`graph_service.domain.knowledge.entries`.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from graph_service.domain.anchors import (
    AnchorResult,
    BranchAnchor,
    MoveResult,
    anchor_entry,
    default_anchors,
    move_entry_anchors,
)
from graph_service.domain.held import HELD_REASON, HOLD_RELEASED, RELEASE_BY_LINE_CYPHER, RELEASED_FROM
from graph_service.domain.knowledge.linking import _link_and_record
from graph_service.domain.knowledge.project_scope import RESTRICT_TO_BRANCHES
from graph_service.domain.knowledge.rows import _parse_tags

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


#: Why a branch the author named did not end up holding the entry, kept apart because each
#: calls for a different repair: a branch Council has never seen, a graph defect on a branch
#: it HAS seen, a name git itself refuses as a branch.
ANCHOR_FAILURE_BRANCH_MISSING = "branch_not_in_graph"
ANCHOR_FAILURE_EDGE_REFUSED = "edge_write_refused"
ANCHOR_FAILURE_NOT_A_BRANCH_NAME = "not_a_git_branch_name"


def _anchor_failures(outcome: AnchorResult) -> list[dict[str, str]]:
    """Flatten an anchoring outcome into what a reader can act on.

    A list of objects rather than two lists, because every consumer downstream
    wants to say one sentence per branch that did not take the entry — and a
    consumer that has to remember there are two lists will render one of them
    (the enforcement panel and the answer-quality panel both learned this the
    expensive way).
    """
    return [
        {"branch": name, "reason": ANCHOR_FAILURE_BRANCH_MISSING}
        for name in outcome.missing_branches
    ] + [
        {"branch": name, "reason": ANCHOR_FAILURE_EDGE_REFUSED}
        for name in outcome.unwritable_branches
    ] + [
        {"branch": name, "reason": ANCHOR_FAILURE_NOT_A_BRANCH_NAME}
        for name in outcome.invalid_branches
    ]


async def _anchor_new_entry(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    anchors: list[BranchAnchor] | None,
) -> AnchorResult:
    """Bind a freshly created entry to its branches. Never raises.

    A knowledge entry that was written but not anchored is worse than one that
    was not written: the author is told it succeeded. So the failure is loud in
    the log and visible in the result, while the write itself stands — refusing
    the entry would lose the content, and the migration pass picks up anything
    unanchored on the next branch sweep.

    Returns the whole outcome rather than a count (AF-125). "How many" cannot say
    WHERE the entry landed or WHY a branch was refused, and both belong in the
    answer the author reads: an anchoring that quietly did nothing is invisible
    precisely to the person who could still fix it.
    """
    try:
        chosen = anchors if anchors is not None else await default_anchors(
            repo, project_id,
        )
        if not chosen:
            logger.warning(
                "knowledge entry %s created with no branch anchor — the project "
                "has no default branch in the graph yet; the migration pass will "
                "bind it after the next branch sweep", fqn,
            )
            return AnchorResult()
        outcome = await anchor_entry(
            repo, project_id=project_id, entry_fqn=fqn, anchors=chosen,
            # Only when the AUTHOR named the branches. Council not knowing a
            # branch someone is working on is the ordinary case, not an error,
            # and binding the entry to the defaults instead publishes the note
            # its author meant to keep beside their own work. The defaults path
            # (``anchors is None``) must never create anything: those branches
            # exist by definition, and a miss there is a real graph gap.
            create_missing=anchors is not None,
        )
    except Exception:
        logger.exception("could not anchor knowledge entry %s", fqn)
        return AnchorResult()
    else:
        return outcome


async def _place_revived_entry(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    anchors: list[BranchAnchor] | None,
) -> MoveResult | None:
    """Place an entry that a new write brought back from deletion, as a new entry is placed.

    ADR-116. An anchor does not move as a side effect of an EDIT, because an edit made from
    somebody's feature branch must not drag a settled entry out of the view its readers have.
    A deleted entry has no readers, and the write reviving it is a new act of placement,
    measured from the writer's tree like any other write — so it lands exactly where
    :func:`_anchor_new_entry` would put a fresh entry. Keeping the old anchor instead is the
    trap that made a misfiling unrepairable: delete, store again from the right tree, and
    the entry came back on the wrong branch.

    ``None`` means nothing was re-placed — no target (a project with no branches), or a
    failure, which is logged. The caller then reports the request as not applied rather than
    claiming a placement that did not happen. Never raises, for ``_anchor_new_entry``'s reason:
    losing the content to protect its placement would lose the larger thing.
    """
    try:
        chosen = anchors if anchors is not None else await default_anchors(
            repo, project_id,
        )
        if not chosen:
            return None
        moved = await move_entry_anchors(
            repo, project_id=project_id, entry_fqn=fqn, anchors=chosen,
            # The write path's rule: a branch is invented only when a WRITER measured it.
            create_missing=anchors is not None,
        )
        if anchors and moved.complete:
            await repo.query(RESTRICT_TO_BRANCHES, fqn=fqn)
        return moved
    except Exception:
        logger.exception("could not re-place revived knowledge entry %s", fqn)
        return None


async def _anchor_an_orphaned_draft(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    patterns: list[str] | None,
) -> int:
    """Give anchors to a draft that has none, and report how many links that produced.

    Returns 0 — changing nothing — whenever the draft already has anchors, or the caller
    brought none. Both are the common case and neither is a failure.

    Strictly additive by construction, and that is the whole argument for doing it without
    consulting the author: an entry with no ``affected_patterns`` reaches no file, so anything
    written here can only start delivery. Content, title and an author's own anchors are never
    touched.
    """
    if not patterns:
        return 0

    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
        # Aliased to its own property name, deliberately. The first version returned
        # ``AS patterns`` and read ``.get("affected_patterns")``, so the read was always
        # ``None``, ``_parse_tags(None)`` was ``[]``, and the guard below could never fire —
        # the function overwrote author-chosen anchors on every call. Found by session 0d by
        # RUNNING it twice: the second call must return 0 and returned 17.
        "RETURN k.affected_patterns AS affected_patterns",
        fqn=fqn, pid=project_id,
    )
    if not rows or _parse_tags(rows[0].get("affected_patterns")):
        return 0  # never overwrite anchors somebody already chose

    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
        "SET k.affected_patterns = $patterns",
        fqn=fqn, pid=project_id, patterns=json.dumps(patterns),
    )
    return (await _link_and_record(repo, project_id, fqn, patterns)).linked


async def settle_placement(
    repo: Neo4jRepository, result: dict[str, Any], placement: MoveResult | None, *, releasing: bool,
    held_reason: str = "",
) -> None:
    """Lift the hold a write from an established line resolved, or say where a revived entry went.

    The hold is lifted only when the body was written and the entry lies wholly on the writer's line; otherwise it
    stays held — the side on which nobody is served a claim too early — a failed anchor is said as usual, and so is
    the hold (``held_reason``, the entry's own): the writer must not take a held entry for one it updated.
    """
    if releasing and placement is not None and placement.complete and "error" not in result:
        await repo.query(RELEASE_BY_LINE_CYPHER, fqn=str(result.get("fqn") or ""))
        result[HOLD_RELEASED] = True
        result[RELEASED_FROM] = placement.before
        return
    report_placement(result, placement)
    if held_reason and "error" not in result:
        result[HELD_REASON] = held_reason


def report_placement(result: dict[str, Any], placement: MoveResult | None) -> None:
    """Say where a revived entry was placed, when the write that revived it landed."""
    if placement is not None and "error" not in result:
        # Where the revived entry was before this write took it — said, because a
        # writer who revived an entry to repair its branch needs to see the repair,
        # and one who did not needs to see that the placement changed.
        if placement.complete and not placement.unchanged:
            result["reanchored_from"] = placement.before
        failures = _anchor_failures(placement.added)
        if failures:
            result["anchor_failures"] = failures
