"""``AnalysisQueueReconciliationSweepWorkflow`` calls the sweep once and returns its result (ADR-164).

The workflow is thin — one activity, its result surfaced — so the tests pin exactly that, with a
capture-style fake registered under the real activity's name (as the lifecycle sweep's tests do).
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.analysis_queue_reconciliation import AnalysisQueueReconcileResult
from orchestrator_service.workflows.analysis_queue_reconciliation import (
    AnalysisQueueReconciliationSweepInput,
    AnalysisQueueReconciliationSweepWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-analysis-queue-reconciliation"

_sweep_return = {"result": AnalysisQueueReconcileResult()}
_sweep_calls = {"count": 0}


@activity.defn(name="sweep_orphan_analysis_queues")
async def fake_sweep() -> AnalysisQueueReconcileResult:
    _sweep_calls["count"] += 1
    return _sweep_return["result"]


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _sweep_return["result"] = AnalysisQueueReconcileResult()
    _sweep_calls["count"] = 0


async def _run(env: WorkflowEnvironment) -> AnalysisQueueReconcileResult:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalysisQueueReconciliationSweepWorkflow],
        activities=[fake_sweep],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            AnalysisQueueReconciliationSweepWorkflow.run,
            AnalysisQueueReconciliationSweepInput(),
            id="test-analysis-queue-reconciliation-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_sweep_runs_once_and_its_result_comes_back() -> None:
    _sweep_return["result"] = AnalysisQueueReconcileResult(
        examined=194, terminated=166, skipped_live=28, terminated_project_ids=["p1", "p2"],
    )
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _sweep_calls["count"] == 1
    assert (out.examined, out.terminated, out.skipped_live) == (194, 166, 28)
    assert out.terminated_project_ids == ["p1", "p2"]


@pytest.mark.asyncio
async def test_an_empty_sweep_is_clean() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _sweep_calls["count"] == 1
    assert (out.examined, out.terminated) == (0, 0)
