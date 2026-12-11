"""Temporal activity: tell the graph which commit a repository's base-line nodes describe (KR-66).

The last write of an analysis to the graph, after its last write of code nodes. What the graph does
with the record — which fingerprints a review may sign with a commit — is graph-service's
`domain.described_commit`.
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    DescribedCommit,
    GraphServiceStub,
    RecordDescribedCommitsRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub, deadline_for_budget
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: One statement by an index seek. Below the generic transport default, so it is not a `*_BUDGET_S`;
#: the workflow spends this same number as the activity's `start_to_close_timeout`.
DESCRIBED_COMMIT_TIMEOUT_SECONDS = 60


@activity.defn
async def record_described_commits(project_id: str, commits: dict[str, str]) -> dict[str, Any]:
    """Record ``commits`` — ``{repository_id: sha}``, the commit this analysis read each repository at.

    Raises when the graph could not be told: the workflow puts the cause into the job's errors. A
    repository with no base line in the graph yet is not a failure — the branch pass writes the
    line, and until an analysis ends with the line there it is signed on its tip, as before; the
    result names such repositories and so does a WARNING.

    The return hint is ``Any``-valued and must stay that way: Temporal validates a result against
    this annotation while decoding it inside the workflow (see `version_edges`).
    """
    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(DESCRIBED_COMMIT_TIMEOUT_SECONDS),
    )
    try:
        reply = await stub.record_described_commits(RecordDescribedCommitsRequest(
            project_id=project_id,
            commits=[DescribedCommit(repo_id=repo_id, sha=sha) for repo_id, sha in sorted(commits.items())],
        ))
    finally:
        await close_channel_safely(channel)
    if reply.without_base_line:
        logger.warning(
            "No base line in the graph yet for %s of project %s: the commit the analysis read is not "
            "recorded for them, and their line is signed on its tip until an analysis ends with it written",
            ", ".join(reply.without_base_line), project_id,
        )
    return {
        "recorded_repo_ids": list(reply.recorded_repo_ids),
        "without_base_line": list(reply.without_base_line),
    }
