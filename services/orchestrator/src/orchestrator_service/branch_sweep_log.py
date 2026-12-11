"""The branch sweep's closing line in the journal: what one project's pass did, unmeasured kept apart from zero.

Its own module so the sweep's module does not grow past its recorded size (``tests/size_ratchet_baseline.json``).
The caller passes its logger, so the line keeps the logger name operators filter on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import logging

    from orchestrator_service.activities.sync_branches import BranchSyncResult

__all__ = ["log_branch_sync"]


def log_branch_sync(logger: logging.Logger, project_id: str, result: BranchSyncResult) -> None:
    """Say what the pass did — and warn about a parent loop it left, which costs readers the default branch."""
    def measured(value: int | None) -> object:
        return "not reached" if value is None else value

    logger.info(
        "branch sync: project=%s repos=%d branches=%d unchanged=%d edges=%d deleted=%d "
        "refused=%d errors=%d cycles_after_write=%d parents_cleared=%d "
        "content_merges_unchecked=%s anchors_readmitted=%s anchors_undecided=%s "
        "deletions_deferred=%s",
        project_id, result.repos_synced, result.branches_upserted,
        result.branches_unchanged, result.edges_written, result.marked_deleted,
        len(result.refused), len(result.errors), result.cycles_after_write,
        result.parent_edges_cleared, measured(result.content_merges_unchecked),
        measured(result.anchors_readmitted), measured(result.anchors_undecided),
        measured(result.deletions_deferred),
    )
    if result.cycles_after_write:
        logger.warning(
            "branch sync: project=%s left %d branch(es) on a parent loop — each of them "
            "reads the other's knowledge and neither reads the default branch's (ADR-104)",
            project_id, result.cycles_after_write,
        )
