"""Read the host CLI's model names through the host worker.

The list a project chooses its reviewer from is the INSTALLATION's (ADR-166), and
on an installation whose ``claude`` CLI talks to its own gateway that list is the
CLI's own configuration — not an environment variable someone must keep in step.
This workflow is the ask: review-service starts it by name, the orchestrator runs
it, and the host worker answers with the names in ``~/.claude/settings.json``.

It is a NEW workflow, so no ``workflow.patched`` guard is needed: no history was
recorded by an older code path. ``NondeterminismError`` is fail-fast on purpose —
the read is disposable and refreshed on a timer, so a workflow that cannot replay
must die rather than retry forever out of sight.

An absent host worker or a failed read is NOT raised: it comes back as a reason on
the result. The caller keeps the list it already had, and a settings page must not
fail because a background refresh could not ask.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_budgets import READ_CLAUDE_MODELS_BUDGET_SECONDS
    from ai_council_shared.agent_job_contract import AGENT_JOB_QUEUE
    from ai_council_shared.workflows.claude_models import ClaudeModels

    from orchestrator_service.failure_messages import activity_reason
    from orchestrator_service.workflows.out_of_band import execute_out_of_band_activity

#: The activity reads one file. The shared constant is the budget; this workflow
#: must sit at or above it so Temporal never kills a read that is about to answer.
_ACTIVITY_TIMEOUT = timedelta(seconds=READ_CLAUDE_MODELS_BUDGET_SECONDS)

#: Shorter than the helper's default pickup bound on purpose: this is a refresh,
#: repeated on a timer, and a minute spent waiting for an absent worker holds the
#: next refresh for nothing. Five seconds answers "nobody is polling" promptly.
_PICKUP_TIMEOUT = timedelta(seconds=5)

#: One attempt: the activity is a file read, and the next refresh is the retry.
_NO_RETRY = RetryPolicy(maximum_attempts=1)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ReadClaudeModelsWorkflow:
    """Answer with the model names the host worker can see, or the reason it could not."""

    @workflow.run
    async def run(self) -> ClaudeModels:
        try:
            return await execute_out_of_band_activity(
                "read_claude_models",
                task_queue=AGENT_JOB_QUEUE,
                schedule_to_start_timeout=_PICKUP_TIMEOUT,
                start_to_close_timeout=_ACTIVITY_TIMEOUT,
                retry_policy=_NO_RETRY,
                result_type=ClaudeModels,
            )
        except Exception as exc:  # noqa: BLE001 — every failure is one answer
            # `activity_reason` names the activity's own sentence; for a job nobody
            # took it is the helper's "no worker took … on '…'" reason.
            return ClaudeModels(reason=activity_reason(exc))
