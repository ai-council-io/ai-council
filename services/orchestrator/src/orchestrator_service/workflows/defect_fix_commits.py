"""Ferrying one search for defect fix commits to the orchestrator's own queue and back (DF-7.5).

Exists for the reason `ResolveReviewBasesWorkflow` does: a caller (`list_defects`, the Defects page) waits inline for
an ANSWER, and the orchestrator's RPC surface reaches an activity only through Temporal. Nothing durable, nothing to
poll — `FindDefectFixCommits` awaits this workflow's result and hands it on.

The queue is in-stack (the orchestrator owns ``/clones`` and git), so the dispatch is the bare
``workflow.execute_activity`` that `test_out_of_band_dispatch.py` allows for it.

``failure_exception_types=[workflow.NondeterminismError]`` — fail fast (ADR-047): the workflow is disposable and
per-call, and a caller that gets no answer simply asks again.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.defect_fix_commits import FIX_COMMITS_ACTIVITY_SECONDS

#: One attempt: the activity reports what git said as data and never raises on it, so a retry could only fire on an
#: infrastructure fault, and the reader asks again.
_ONE_ATTEMPT = RetryPolicy(maximum_attempts=1)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class FindDefectFixCommitsWorkflow:
    """One activity, its answer returned whole."""

    @workflow.run
    async def run(self, project_id: str, branch: str, base: str, defect_ids: list[str]) -> dict[str, Any]:
        """The activity's answer — a plain dict, for the sandbox reason `ResolveReviewBasesWorkflow.run` names."""
        return await workflow.execute_activity(
            "find_defect_fix_commits",
            args=[project_id, branch, base, defect_ids],
            start_to_close_timeout=timedelta(seconds=FIX_COMMITS_ACTIVITY_SECONDS),
            retry_policy=_ONE_ATTEMPT,
        )
