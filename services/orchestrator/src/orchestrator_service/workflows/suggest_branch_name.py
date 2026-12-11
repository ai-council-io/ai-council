"""One-shot branch-name draft for the New Task dialog «suggest» button.

The only workflow in this package that exists purely to ferry a synchronous
one-shot LLM generation to the host ``agent-job-worker`` and hand the string
back. There is no durable state and nothing to poll: the caller (the
``SuggestBranchName`` RPC) awaits this workflow's result inline, so the whole
point is returning the name the model produced.

The generation runs on the host worker because that is where a logged-in
``claude`` lives for Council-side jobs. The activity is dispatched BY NAME onto
the dedicated ``ai-council-agent-jobs`` queue (never the shared orchestrator
queue — the host worker registers only the host-job activities, so on a shared
queue it would steal and fail sibling activities it lacks; proven live, ADR-055).

Short-lived by construction: the activity is a single no-tools ``claude -p`` run
with its own wall-clock cap, no retry (a dialog click that fails is retried by
the human, not by Temporal — an automatic re-run would only add latency to an
interactive wait), and a deterministic-per-call workflow id minted by the RPC.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_budgets import (
        SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
    )
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        BranchNameInput,
    )

    from orchestrator_service.workflows.out_of_band import (
        execute_out_of_band_activity,
    )


#: Temporal's allowance for the activity attempt. DERIVED from the op's shared
#: budget (``agent_budgets``) rather than written as its own number, so the
#: clocks cannot drift apart: the activity's internal run cap IS the budget
#: (60s), this sits a margin above it so Temporal never kills a run that is
#: about to finish, and the RPC's transport deadline
#: (``deadline_for_budget(budget)``) sits above THAT so the caller receives the
#: activity's specific error instead of its own timer.
_SUGGEST_TIMEOUT = timedelta(seconds=SUGGEST_BRANCH_NAME_BUDGET_SECONDS + 30)

#: No automatic retry: this backs an interactive click, the caller is waiting
#: inline, and a second LLM attempt would just stretch the wait before the human
#: decides to click again.
_SUGGEST_RETRY = RetryPolicy(maximum_attempts=1)


@dataclass
class SuggestBranchNameInput:
    #: The operator's task title — the only input the name derives from.
    task_title: str
    #: Whoever pressed the button. Audit only (the run writes nothing).
    user_id: str = ""


@workflow.defn
class SuggestBranchNameWorkflow:
    @workflow.run
    async def run(self, inp: SuggestBranchNameInput) -> str:
        # Dispatch BY NAME — the orchestrator does not import the host worker's
        # package (no compile-time coupling in either direction).
        # The agent-job worker runs on the HOST, not in the compose stack, so
        # "nobody is polling" is a routine state and an absent worker fails
        # nothing on its own. Without the pickup bound this helper applies, an
        # interactive click would wait on a dead queue until the workflow
        # expired — the worst place to hang, since a human is watching.
        return await execute_out_of_band_activity(
            "run_suggest_branch_name",
            # One VERSIONED payload, not one bare string (AF-254): a host worker that
            # predates this release refuses with a sentence naming the remedy instead of
            # silently doing less than was asked.
            args=[BranchNameInput(task_title=inp.task_title)],
            task_queue=AGENT_JOB_QUEUE,
            start_to_close_timeout=_SUGGEST_TIMEOUT,
            retry_policy=_SUGGEST_RETRY,
            result_type=str,
        )
