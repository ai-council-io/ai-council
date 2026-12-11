"""An activity's git is stopped by the activity itself, before Temporal stops the activity.

2026-09-20, production: ``refresh_branch_refs`` ran under a 600 s ``start_to_close`` and waited on a
``git fetch`` allowed 1 800 s. Temporal fired first on every heavy pass: the activity was cancelled,
the fetch was signalled mid-download, the record said "cancelled", and each attempt left a ~300 MB
``tmp_pack_*`` in the clone until 171 of them filled the disk.

The fix has two halves, and this drives both through a REAL Temporal test server and a REAL child
process: the worker's ``WorkAllowanceInterceptor`` opens an allowance from the activity's own
``start_to_close``, and ``clone_repo._run_subprocess`` waits for the shorter of the git's timeout
and what is left of it. The child is ``sleep`` standing in for a fetch that will not finish — the
one true boundary here is the process, and a process is what runs.

The second test is the control: the same activity on a worker WITHOUT the interceptor must lose
the race to Temporal. If it did not, the first test would pass for a reason that is not the
interceptor.
"""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

import pytest
from orchestrator_service.activities import clone_repo
from orchestrator_service.work_allowance_interceptor import WorkAllowanceInterceptor
from temporalio import activity, workflow
from temporalio.client import WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Interceptor, UnsandboxedWorkflowRunner, Worker

QUEUE = "allowance-test"

#: What the activity's git asks for: the production mirror fetch's own timeout.
_REQUESTED_S = 1_800.0

#: The activity's ``start_to_close``: long enough for a process to start and be reaped, short
#: enough that the control arm — which waits for Temporal — costs seconds, not minutes.
_START_TO_CLOSE_S = 4.0


@activity.defn(name="allowance_test_slow_git")
async def slow_git(requested: float) -> tuple[int, str]:
    """A git that will not finish, asked for the mirror fetch's own timeout."""
    return await clone_repo._run_subprocess(  # noqa: SLF001
        ["sleep", "60"], env={}, timeout=requested,
    )


@workflow.defn(name="AllowanceTestWorkflow")
class AllowanceTestWorkflow:
    @workflow.run
    async def run(self, requested: float) -> tuple[int, str]:
        return await workflow.execute_activity(
            slow_git,
            requested,
            start_to_close_timeout=timedelta(seconds=_START_TO_CLOSE_S),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


async def _run(interceptors: list[Interceptor]) -> tuple[int, str]:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[AllowanceTestWorkflow],
            activities=[slow_git],
            interceptors=interceptors,
            workflow_runner=UnsandboxedWorkflowRunner(),
        )
        async with worker:
            return await env.client.execute_workflow(
                AllowanceTestWorkflow.run,
                _REQUESTED_S,
                id=f"allowance-{uuid.uuid4()}",
                task_queue=QUEUE,
                execution_timeout=timedelta(seconds=60),
            )


@pytest.mark.asyncio
async def test_the_activity_stops_its_git_and_reports_why() -> None:
    started = time.monotonic()

    rc, stderr = await _run([WorkAllowanceInterceptor()])

    elapsed = time.monotonic() - started
    assert rc == -1
    assert "time allowance ran out" in stderr, stderr
    assert "Operation timed out" in stderr, "the transient classifier reads this prefix"
    assert elapsed < _START_TO_CLOSE_S + 3.0, f"took {elapsed:.1f}s — Temporal fired, not us"


@pytest.mark.asyncio
async def test_without_the_interceptor_temporal_fires_first() -> None:
    """The control. Same activity, same child, no allowance opened: the git's own 1 800 s is the
    only cap it knows, so Temporal's four seconds win and the activity is failed by timeout —
    exactly the production failure."""
    with pytest.raises(WorkflowFailureError) as failure:
        await _run([])

    assert isinstance(failure.value.cause, ActivityError)
