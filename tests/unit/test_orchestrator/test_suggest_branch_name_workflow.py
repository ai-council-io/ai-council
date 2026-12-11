"""Tests for ``SuggestBranchNameWorkflow``.

The activity is replaced with a capture-style fake so we can assert the ferry's
shape without any real host agent. The load-bearing structural fact — the
generation runs on the DEDICATED ``ai-council-agent-jobs`` queue, never the
shared orchestrator queue — is proven by registering the fake
``run_suggest_branch_name`` ONLY on a worker polling ``AGENT_JOB_QUEUE``: if the
workflow dispatched it anywhere else the workflow would never complete.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from ai_council_shared.agent_job_contract import BranchNameInput
from orchestrator_service.failure_messages import activity_reason
from orchestrator_service.workflows.suggest_branch_name import (
    AGENT_JOB_QUEUE,
    SuggestBranchNameInput,
    SuggestBranchNameWorkflow,
)
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-suggest-branch-name"

_received: list[str] = []
_reply = {"value": "feature/add-oauth-login"}
_should_raise = {"value": False}


@pytest.fixture(autouse=True)
def _reset() -> None:  # type: ignore[no-untyped-def]
    _received.clear()
    _reply["value"] = "feature/add-oauth-login"
    _should_raise["value"] = False


@activity.defn(name="run_suggest_branch_name")
# The REAL payload type on both sides — see the same note in the judge sweep (AF-254).
async def fake_run_suggest_branch_name(job: BranchNameInput) -> str:
    _received.append(job.task_title)
    if _should_raise["value"]:
        raise RuntimeError("agent run timed out")
    return _reply["value"]


async def _run(env: WorkflowEnvironment, title: str) -> str:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[SuggestBranchNameWorkflow],
    )
    # ``run_suggest_branch_name`` is served ONLY on the dedicated agent-jobs
    # queue — this is what proves the dispatch targets AGENT_JOB_QUEUE.
    host_worker = Worker(
        env.client,
        task_queue=AGENT_JOB_QUEUE,
        activities=[fake_run_suggest_branch_name],
    )
    tasks = [
        asyncio.create_task(_worker_run(main_worker)),
        asyncio.create_task(_worker_run(host_worker)),
    ]
    try:
        return await env.client.execute_workflow(
            SuggestBranchNameWorkflow.run,
            SuggestBranchNameInput(task_title=title, user_id="user-1"),
            id="test-suggest-branch-name",
            task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_dispatched_on_agent_queue_and_returns_name() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        result = await _run(env, "Add OAuth login")

    # The generation ran on the agent-jobs queue (else the never completes) and
    # ferried the title across + the drafted name back.
    assert _received == ["Add OAuth login"]
    assert result == "feature/add-oauth-login"


@pytest.mark.asyncio
async def test_activity_failure_propagates_as_workflow_failure() -> None:
    """The dialog waits inline, so an activity raise must reach the caller as a
    workflow failure (the servicer unwraps it to the activity's cause). With
    ``maximum_attempts=1`` there is no automatic retry to hide behind."""
    _should_raise["value"] = True

    async with await WorkflowEnvironment.start_time_skipping() as env:
        with pytest.raises(WorkflowFailureError) as exc_info:
            await _run(env, "Add OAuth login")

    # The activity's own sentence rides the failure chain. Assert it through
    # ``activity_reason`` — the SAME unwrap the servicer applies before the
    # dialog sees it. Asserting on ``str(cause)`` directly would only ever read
    # Temporal's anonymous "Activity task failed" wrapper, so it would pass on
    # a build where the real cause had been lost.
    cause = exc_info.value.cause
    assert cause is not None
    assert "agent run timed out" in activity_reason(cause)
    # Exactly one attempt — no retry stretched the interactive wait.
    assert _received == ["Add OAuth login"]
