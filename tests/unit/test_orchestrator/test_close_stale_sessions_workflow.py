"""Tests for CloseStaleSessionsWorkflow + close_stale_sessions_activity.

Uses Temporal's time-skipping test server. The activity is mocked so we
exercise workflow orchestration (retries, return shape) without
requiring a live telemetry-service.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.workflows.close_stale_sessions import (
    CloseStaleSessionsInput,
    CloseStaleSessionsOutput,
    CloseStaleSessionsWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-close-stale-sessions"

_calls: list[int] = []
_return_value: int = 0
_should_fail_n_times: int = 0


@activity.defn(name="close_stale_sessions_activity")
async def mock_activity(inactivity_minutes: int) -> int:
    _calls.append(inactivity_minutes)
    if _should_fail_n_times > len(_calls) - 1:
        raise RuntimeError("transient telemetry-service error")
    return _return_value


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _return_value, _should_fail_n_times
    _calls.clear()
    _return_value = 0
    _should_fail_n_times = 0


async def _run(
    env: WorkflowEnvironment,
    inp: CloseStaleSessionsInput | None = None,
) -> CloseStaleSessionsOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[CloseStaleSessionsWorkflow],
        activities=[mock_activity],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            CloseStaleSessionsWorkflow.run,
            inp or CloseStaleSessionsInput(),
            id="test-close-stale",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class TestCloseStaleSessionsWorkflow:
    @pytest.mark.asyncio
    async def test_returns_count_from_activity(self) -> None:
        global _return_value
        _return_value = 7
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)
        assert result.closed_count == 7
        assert _calls == [60]  # default inactivity_minutes

    @pytest.mark.asyncio
    async def test_zero_closed_when_nothing_stale(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)
        assert result.closed_count == 0
        assert len(_calls) == 1

    @pytest.mark.asyncio
    async def test_custom_inactivity_minutes_propagated(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env, CloseStaleSessionsInput(inactivity_minutes=180))
        assert result.closed_count == 0
        assert _calls == [180]

    @pytest.mark.asyncio
    async def test_transient_failure_retried(self) -> None:
        """Activity fails once, succeeds on retry — workflow returns count."""
        global _return_value, _should_fail_n_times
        _return_value = 3
        _should_fail_n_times = 1
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)
        assert result.closed_count == 3
        # Activity called 2 times total: 1 failure + 1 success
        assert len(_calls) == 2
