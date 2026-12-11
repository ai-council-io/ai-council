"""The last graph write of an analysis: which commit the base-line nodes now describe (KR-66).

A function outside `AnalyzeProjectWorkflow`: that class and its `run` stand at their recorded size.

What it does NOT do: say anything for a run whose input carries no repository ids (an input from
before ``repos_resolved``), or for a repository whose start commit the preparation step could not
read — their base line stays signed on its tip, as before.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, CancelledError

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.described_commit import (
        DESCRIBED_COMMIT_TIMEOUT_SECONDS,
        record_described_commits,
    )
    from orchestrator_service.failure_messages import human_reason

if TYPE_CHECKING:
    from collections.abc import Mapping

    from orchestrator_service.analysis_request import AnalyzeProjectInput

#: A run recorded before this command existed replays without it.
DESCRIBED_COMMIT_PATCH = "base-line-described-commit"


async def record_what_the_analysis_described(
    input: AnalyzeProjectInput, start_commits: Mapping[str, Mapping[str, str]],  # noqa: A002
) -> list[str]:
    """Tell the graph the commit each repository was READ at — ``start_commits``, by repository name
    — never the tip git shows by now. Returns what belongs in the job's errors."""
    if not input.repos_resolved or not workflow.patched(DESCRIBED_COMMIT_PATCH):
        return []
    commits = {
        repo.repository_id: sha
        for repo in input.repos
        if repo.repository_id and (sha := start_commits.get(repo.name, {}).get("sha"))
    }
    if not commits:
        return []
    try:
        await workflow.execute_activity(
            record_described_commits,
            args=[input.project_id, commits],
            start_to_close_timeout=timedelta(seconds=DESCRIBED_COMMIT_TIMEOUT_SECONDS),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
    except (CancelledError, ActivityError) as exc:
        if isinstance(exc, CancelledError) or isinstance(exc.__cause__, CancelledError):
            raise
        workflow.logger.error("Recording the analysed commit failed for project %s: %r", input.project_id, exc)
        return [f"Recording the analysed commit failed: {human_reason(exc)}"]
    return []
