"""``ClaudeConnectionCheckWorkflow`` — the ferry behind «Check now» on System health (RN-1.0).

The load-bearing structural fact: the check runs on the DEDICATED ``ai-council-agent-jobs`` queue,
where the host ``agent-job-worker`` and its ``claude`` live. Proven by registering the fake
``run_claude_connection_check`` ONLY on a worker polling ``AGENT_JOB_QUEUE``: dispatched anywhere
else, the workflow would never complete.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from ai_council_shared.agent_job_contract import ConnectionCheckInput, ConnectionCheckResult
from orchestrator_service.failure_messages import activity_reason
from orchestrator_service.workflows.claude_connection_check import (
    AGENT_JOB_QUEUE,
    ClaudeConnectionCheckInput,
    ClaudeConnectionCheckWorkflow,
)
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-claude-connection-check"

_received: list[ConnectionCheckInput] = []
_should_raise = {"value": False}


@pytest.fixture(autouse=True)
def _reset() -> None:
    _received.clear()
    _should_raise["value"] = False


@activity.defn(name="run_claude_connection_check")
async def fake_run_claude_connection_check(job: ConnectionCheckInput) -> ConnectionCheckResult:
    _received.append(job)
    if _should_raise["value"]:
        raise RuntimeError("the worker could not read its settings.json")
    return ConnectionCheckResult(
        verdict="not_answered", reason="API Error: 401 invalid token",
        answered_by=[], base_url="http://proxy.corp:8317", cli_version="2.1.281 (Claude Code)",
        seconds=1.5,
    )


async def _run(env: WorkflowEnvironment) -> ConnectionCheckResult:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_worker = Worker(env.client, task_queue=QUEUE, workflows=[ClaudeConnectionCheckWorkflow])
    host_worker = Worker(
        env.client, task_queue=AGENT_JOB_QUEUE, activities=[fake_run_claude_connection_check],
    )
    tasks = [
        asyncio.create_task(_worker_run(main_worker)),
        asyncio.create_task(_worker_run(host_worker)),
    ]
    try:
        return await env.client.execute_workflow(
            ClaudeConnectionCheckWorkflow.run,
            ClaudeConnectionCheckInput(user_id="admin-1"),
            id="test-claude-connection-check",
            task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_check_runs_on_the_host_queue_and_its_verdict_comes_back_whole() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        result = await _run(env)

    assert len(_received) == 1
    assert result == ConnectionCheckResult(
        verdict="not_answered", reason="API Error: 401 invalid token",
        answered_by=[], base_url="http://proxy.corp:8317", cli_version="2.1.281 (Claude Code)",
        seconds=1.5,
    )


@pytest.mark.asyncio
async def test_a_check_that_could_not_run_fails_once_with_its_own_words() -> None:
    """The button waits inline: no automatic retry stretches the wait, and the activity's
    sentence rides the failure to the servicer (`activity_reason`)."""
    _should_raise["value"] = True

    async with await WorkflowEnvironment.start_time_skipping() as env:
        with pytest.raises(WorkflowFailureError) as exc_info:
            await _run(env)

    cause = exc_info.value.cause
    assert cause is not None
    assert "could not read its settings.json" in activity_reason(cause)
    assert len(_received) == 1
