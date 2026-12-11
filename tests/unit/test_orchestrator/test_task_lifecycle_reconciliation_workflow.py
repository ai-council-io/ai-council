"""Tests for ``TaskLifecycleReconciliationSweepWorkflow`` (T14.3, KI-2).

Uses ``WorkflowEnvironment.start_time_skipping`` with a capture-style fake
activity registered under the real activity's name (cf.
``test_task_snapshot_cleanup_workflow.py``). The workflow is thin — call the
sweep activity, surface its result — so the tests pin exactly that: the
activity is invoked and its result threads into the output.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.task_lifecycle_reconciliation import (
    TaskLifecycleReconcileResult,
)
from orchestrator_service.workflows.task_lifecycle_reconciliation import (
    TaskLifecycleReconciliationSweepInput,
    TaskLifecycleReconciliationSweepWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-task-lifecycle-reconciliation"

_sweep_return = {"result": TaskLifecycleReconcileResult()}
_sweep_calls = {"count": 0}


@activity.defn(name="sweep_orphan_task_lifecycle_workflows")
async def fake_sweep() -> TaskLifecycleReconcileResult:
    _sweep_calls["count"] += 1
    return _sweep_return["result"]


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _sweep_return["result"] = TaskLifecycleReconcileResult()
    _sweep_calls["count"] = 0


async def _run(env: WorkflowEnvironment) -> TaskLifecycleReconcileResult:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskLifecycleReconciliationSweepWorkflow],
        activities=[fake_sweep],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            TaskLifecycleReconciliationSweepWorkflow.run,
            TaskLifecycleReconciliationSweepInput(),
            id="test-task-lifecycle-reconciliation-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_invokes_sweep_and_threads_result() -> None:
    _sweep_return["result"] = TaskLifecycleReconcileResult(
        examined=5, terminated=2, skipped_active=2, skipped_young=1,
        terminated_task_ids=["t1", "t2"],
    )
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep_calls["count"] == 1
    assert out.examined == 5  # noqa: PLR2004
    assert out.terminated == 2  # noqa: PLR2004
    assert out.terminated_task_ids == ["t1", "t2"]


@pytest.mark.asyncio
async def test_empty_sweep_is_clean() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep_calls["count"] == 1
    assert out.examined == 0
    assert out.terminated == 0
