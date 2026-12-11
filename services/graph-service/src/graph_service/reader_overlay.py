"""Where a reader's branch lives and how stale its overlay is. Read by the delivery roads
(``delivery_rpcs._reader_on_line``) and by ``GraphServiceImpl._overlay_lag``, so it is a module
of its own rather than a part of either.
"""

from __future__ import annotations

import logging

from graph_service.domain import branches
from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


async def _overlay_of(
    repo: Neo4jRepository, project_id: str, branch: str, repo_id: str,
) -> tuple[str, dict[str, str]] | None:
    """The repository ``branch`` lives in and its overlay's staleness — ``None`` when the branch cannot be
    placed (no branch, a name two repositories share) or the graph will not answer. The last is logged at
    WARNING: the path roads run this as a task nobody awaits, so the log is the only place its failure can
    be read. Read by `GraphServiceImpl._overlay_lag` and `_reader_on_line`."""
    if not branch:
        return None
    try:
        resolved_repo = repo_id or await branches.resolve_branch_repo(repo, project_id=project_id, name=branch)
        if not resolved_repo:
            return None
        lag = await branches.overlay_staleness(repo, project_id=project_id, repo_id=resolved_repo, name=branch)
    except Exception:
        logger.warning("could not read overlay staleness for %s@%s", branch, project_id, exc_info=True)
        return None
    return resolved_repo, lag
