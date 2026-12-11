"""``ReadClaudeModelsWorkflow`` asks the host worker, on the host worker's queue.

The activity is replaced with a fake registered ONLY on ``AGENT_JOB_QUEUE``: if the
workflow dispatched it anywhere else, it would never be taken and this file would
hang — which is the structural fact a real host worker provides in production.

A failure — no worker, or a worker whose read failed — is the RESULT, not an
exception: the caller refreshes on a timer and keeps the list it already has.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from ai_council_shared.agent_job_contract import AGENT_JOB_QUEUE
from ai_council_shared.workflows.claude_models import ClaudeModelOption, ClaudeModels
from orchestrator_service.workflows.claude_models import ReadClaudeModelsWorkflow
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-read-claude-models"

_fail = {"value": False}


@activity.defn(name="read_claude_models")
async def fake_read_claude_models() -> ClaudeModels:
    if _fail["value"]:
        raise RuntimeError("the settings file could not be read")
    return ClaudeModels(
        models=[ClaudeModelOption(id="deepseek-flash[1m]", label="deepseek-flash[1m]")],
        source="/home/operator/.claude/settings.json",
    )


@contextlib.asynccontextmanager
async def _workers(env: WorkflowEnvironment, *, with_host_worker: bool):  # noqa: ANN202 — test helper
    async def _run(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    workers = [Worker(env.client, task_queue=QUEUE, workflows=[ReadClaudeModelsWorkflow])]
    if with_host_worker:
        workers.append(
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=[fake_read_claude_models]),
        )
    tasks = [asyncio.create_task(_run(worker)) for worker in workers]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _run_workflow(env: WorkflowEnvironment, *, with_host_worker: bool = True) -> ClaudeModels:
    async with _workers(env, with_host_worker=with_host_worker):
        return await asyncio.wait_for(
            env.client.execute_workflow(
                # By NAME, the way review-service starts it: this test is about the
                # dispatch reaching the host queue, not about the client's typing.
                "ReadClaudeModelsWorkflow",
                id="test-read-claude-models",
                task_queue=QUEUE,
                result_type=ClaudeModels,
            ),
            timeout=30,
        )


@pytest.mark.asyncio
async def test_it_returns_the_models_the_host_worker_named() -> None:
    _fail["value"] = False
    async with await WorkflowEnvironment.start_time_skipping() as env:
        answer = await _run_workflow(env)

    assert [model.id for model in answer.models] == ["deepseek-flash[1m]"]
    assert answer.reason == ""


@pytest.mark.asyncio
async def test_a_failed_read_is_an_answer_with_its_reason() -> None:
    _fail["value"] = True
    try:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            answer = await _run_workflow(env)
    finally:
        _fail["value"] = False

    assert answer.models == []
    assert "could not be read" in answer.reason


@pytest.mark.asyncio
async def test_an_absent_host_worker_is_an_answer_not_a_hang() -> None:
    """The pickup bound is what turns "nobody is polling" into a sentence."""
    async with await WorkflowEnvironment.start_time_skipping() as env:
        answer = await _run_workflow(env, with_host_worker=False)

    assert answer.models == []
    assert answer.reason
