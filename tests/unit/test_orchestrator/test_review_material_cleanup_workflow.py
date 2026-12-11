"""Tests for ``ReviewMaterialCleanupSweepWorkflow`` (5.M.3).

Time-skipping environment, a capture-style fake registered under the REAL
activity's own registered name — read off the activity rather than retyped, so a
rename of `sweep_stale_review_material` breaks this file instead of leaving a
fake that stands in for an activity nobody registers any more.

**What these tests do NOT do.** They never touch the filesystem: the sweep's
actual behaviour — which roots age out, on whose mtime, under what floor — is
pinned by `test_stale_review_material_is_swept_by_gits_clock.py`, against real
directories. What is pinned here is only what the workflow layer adds: the
activity is invoked, its count reaches the caller, and a transient failure is
retried rather than ending the tick.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.review_material import (
    sweep_stale_review_material,
)
from orchestrator_service.workflows.review_material_cleanup import (
    ReviewMaterialCleanupSweepInput,
    ReviewMaterialCleanupSweepOutput,
    ReviewMaterialCleanupSweepWorkflow,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-review-material-cleanup"

# Derived, never retyped: the fake must answer to the same name the workflow
# asks for, and that name belongs to the activity.
_ACTIVITY_NAME: str = getattr(
    sweep_stale_review_material, "__temporal_activity_definition",
).name

_sweep = {"removed": 0, "calls": 0, "fail_first": 0}


@activity.defn(name=_ACTIVITY_NAME)
async def fake_sweep() -> int:
    _sweep["calls"] += 1
    if _sweep["calls"] <= _sweep["fail_first"]:
        raise ApplicationError("transient filesystem hiccup")
    return _sweep["removed"]


@pytest.fixture(autouse=True)
def _reset_fake() -> None:
    _sweep.update(removed=0, calls=0, fail_first=0)


async def _run(env: WorkflowEnvironment) -> ReviewMaterialCleanupSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[ReviewMaterialCleanupSweepWorkflow],
        activities=[fake_sweep],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            ReviewMaterialCleanupSweepWorkflow.run,
            ReviewMaterialCleanupSweepInput(),
            id="test-review-material-cleanup-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_workflow_asks_for_the_activity_the_orchestrator_registers() -> None:
    """A count the sweep produced reaches the caller unchanged."""
    _sweep["removed"] = 4
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep["calls"] == 1
    assert out.removed_count == 4  # noqa: PLR2004


@pytest.mark.asyncio
async def test_a_sweep_that_removed_nothing_is_a_clean_tick() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep["calls"] == 1
    assert out.removed_count == 0


@pytest.mark.asyncio
async def test_one_transient_failure_is_retried_rather_than_ending_the_tick() -> None:
    """The sweep is idempotent, so a single filesystem hiccup costs one retry.

    Pins the retry policy's effect, not its literal: a policy of one attempt
    would surface this failure to the schedule, and a policy of many would keep
    hammering a genuinely broken volume instead of leaving it to the next tick.
    """
    _sweep["fail_first"] = 1
    _sweep["removed"] = 2
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)
    assert _sweep["calls"] == 2  # noqa: PLR2004
    assert out.removed_count == 2  # noqa: PLR2004
