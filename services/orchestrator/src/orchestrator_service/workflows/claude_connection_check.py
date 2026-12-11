"""«Check now» on System health (RN-1.0): ferry one connection check to the host worker.

The `SuggestBranchNameWorkflow` shape: a short workflow the ``CheckClaudeConnection`` RPC awaits,
dispatching ``run_claude_connection_check`` BY NAME onto the dedicated ``ai-council-agent-jobs``
queue — the host ``agent-job-worker`` is where Council's ``claude`` lives, and on a shared queue it
would steal and fail sibling activities it lacks (ADR-055).

No retry: a person is watching the button, and a second check would only stretch the wait before
they decide to press again. The activity reports a model that did not answer as a verdict, so a
failure here means the check itself could not run — no worker took it, or the worker could not do
it — and the RPC carries that sentence to the screen.

Fails fast on a nondeterminism error rather than retrying the workflow task forever: one check is
disposable, lives for a minute, and the person presses again; a zombie would only hold its id.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_budgets import CONNECTION_CHECK_BUDGET_SECONDS
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        ConnectionCheckInput,
        ConnectionCheckResult,
    )

    from orchestrator_service.workflows.out_of_band import (
        execute_out_of_band_activity,
    )

#: Temporal's allowance for the attempt, derived from the shared budget: the activity's own caps
#: add up to the budget, and this sits a margin above so Temporal never kills a check that is about
#: to finish — the RPC's transport deadline sits above THAT.
_CHECK_TIMEOUT = timedelta(seconds=CONNECTION_CHECK_BUDGET_SECONDS + 30)

_CHECK_RETRY = RetryPolicy(maximum_attempts=1)


@dataclass
class ClaudeConnectionCheckInput:
    #: Whoever pressed the button. Audit only (the check writes nothing).
    user_id: str = ""


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ClaudeConnectionCheckWorkflow:
    @workflow.run
    async def run(self, inp: ClaudeConnectionCheckInput) -> ConnectionCheckResult:
        del inp  # carried for the workflow's history, read by nobody here
        return await execute_out_of_band_activity(
            "run_claude_connection_check",
            args=[ConnectionCheckInput()],
            task_queue=AGENT_JOB_QUEUE,
            start_to_close_timeout=_CHECK_TIMEOUT,
            retry_policy=_CHECK_RETRY,
            result_type=ConnectionCheckResult,
        )


__all__ = [
    "AGENT_JOB_QUEUE",
    "ClaudeConnectionCheckInput",
    "ClaudeConnectionCheckWorkflow",
]
