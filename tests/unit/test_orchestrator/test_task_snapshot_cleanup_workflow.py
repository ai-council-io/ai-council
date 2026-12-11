"""Tests for ``TaskSnapshotCleanupSweepWorkflow`` (T11.5.c.3.a).

Uses ``WorkflowEnvironment.start_time_skipping`` with a capture-style fake
activity registered under the real activity's name (cf.
``test_dev_server_reconciliation_workflow.py``). The workflow is thin — call the
sweep activity, surface its removed-count — so the tests pin exactly that: the
activity is invoked and its return threads into the output.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.workflows.task_snapshot_cleanup import (
    TaskSnapshotCleanupSweepInput,
    TaskSnapshotCleanupSweepOutput,
    TaskSnapshotCleanupSweepWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-task-snapshot-cleanup"

_sweep_return = {"removed": 0}
_sweep_calls = {"count": 0}


@activity.defn(name="sweep_orphan_task_snapshots")
async def fake_sweep() -> int:
    _sweep_calls["count"] += 1
    return _sweep_return["removed"]


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _sweep_return["removed"] = 0
    _sweep_calls["count"] = 0


async def _run(env: WorkflowEnvironment) -> TaskSnapshotCleanupSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TaskSnapshotCleanupSweepWorkflow],
        activities=[fake_sweep],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            TaskSnapshotCleanupSweepWorkflow.run,
            TaskSnapshotCleanupSweepInput(),
            id="test-task-snapshot-cleanup-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_invokes_sweep_and_threads_removed_count() -> None:
    _sweep_return["removed"] = 3
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep_calls["count"] == 1
    assert out.removed_count == 3  # noqa: PLR2004


@pytest.mark.asyncio
async def test_zero_removed_is_clean() -> None:
    _sweep_return["removed"] = 0
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep_calls["count"] == 1
    assert out.removed_count == 0
