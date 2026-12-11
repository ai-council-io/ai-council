"""Workflow-logic tests for ``UpdateToolkitWorkflow`` (T-VMU).

Uses ``WorkflowEnvironment.start_time_skipping`` with capture-style fake
activities registered under the real names, mirroring the existing
dev-server reconciliation workflow test.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.toolkit import (
    DispatchUpdateResult,
    ToolkitState,
)
from orchestrator_service.workflows.update_toolkit import (
    UpdateToolkitWorkflow,
    UpdateToolkitWorkflowInput,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-update-toolkit"

_dispatch_result: list[DispatchUpdateResult] = []
_poll_states: list[ToolkitState] = []
_begin_calls: list[tuple[str, str, str]] = []
_recorded: list[tuple[str, str, str]] = []


@activity.defn(name="begin_toolkit_update")
async def fake_begin(vm_id: str, target_bundle_id: str, actor_id: str) -> None:
    _begin_calls.append((vm_id, target_bundle_id, actor_id))


@activity.defn(name="dispatch_update_toolkit")
async def fake_dispatch(vm_id: str, target_bundle_id: str) -> DispatchUpdateResult:
    return _dispatch_result[0]


@activity.defn(name="get_vm_toolkit_state")
async def fake_get_state(vm_id: str) -> ToolkitState:
    if _poll_states:
        return _poll_states.pop(0)
    # Default: still on the old bundle, no terminal status → keep polling.
    return ToolkitState(
        installed_bundle_id="bold", update_status="updating",
        requested_bundle_id="bnew", update_error="",
    )


@activity.defn(name="record_toolkit_update_result")
async def fake_record(
    vm_id: str, status: str, bundle_id: str, error: str, actor_id: str,
) -> None:
    _recorded.append((status, bundle_id, error))


@pytest.fixture(autouse=True)
def _reset() -> None:
    _dispatch_result.clear()
    _poll_states.clear()
    _begin_calls.clear()
    _recorded.clear()


async def _run(target: str = "bnew") -> str:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[UpdateToolkitWorkflow],
            activities=[fake_begin, fake_dispatch, fake_get_state, fake_record],
        )

        async def _worker_run(w: Worker) -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await w.run()

        task = asyncio.create_task(_worker_run(worker))
        try:
            return await env.client.execute_workflow(
                UpdateToolkitWorkflow.run,
                UpdateToolkitWorkflowInput(
                    vm_id="vm-1", target_bundle_id=target, actor_id="u-1",
                ),
                id="test-toolkit-update",
                task_queue=QUEUE,
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
class TestUpdateToolkitWorkflow:
    async def test_success_on_rereport(self) -> None:
        _dispatch_result.append(DispatchUpdateResult(scheduled=True, current_bundle_id="bold", error=""))
        _poll_states.append(
            ToolkitState(installed_bundle_id="bnew", update_status="updating",
                         requested_bundle_id="bnew", update_error=""),
        )
        result = await _run()
        assert result == "succeeded"
        assert _begin_calls == [("vm-1", "bnew", "u-1")]
        assert _recorded[-1] == ("succeeded", "bnew", "")

    async def test_immediate_noop_when_already_on_target(self) -> None:
        _dispatch_result.append(
            DispatchUpdateResult(scheduled=True, current_bundle_id="bnew", error=""),
        )
        result = await _run()
        assert result == "succeeded"
        assert _recorded[-1] == ("succeeded", "bnew", "")

    async def test_dispatch_failed_when_agent_offline(self) -> None:
        _dispatch_result.append(
            DispatchUpdateResult(scheduled=False, current_bundle_id="", error="agent not connected"),
        )
        result = await _run()
        assert result == "dispatch_failed"
        assert _recorded[-1][0] == "dispatch_failed"
        assert "agent not connected" in _recorded[-1][2]

    async def test_a_deadline_says_what_was_seen_and_claims_no_rollback(self) -> None:
        """A rollback has its own status and its own echo. At the deadline Council has seen neither,
        so the record says what it did see: the agent still on its bundle, and where to look."""
        _dispatch_result.append(DispatchUpdateResult(scheduled=True, current_bundle_id="bold", error=""))

        result = await _run()

        assert result == "timed_out"
        status, bundle_id, error = _recorded[-1]
        assert (status, bundle_id) == ("timed_out", "")
        assert "bnew" in error
        assert "bold" in error
        assert "rolled back" not in error
        assert "journalctl -u council-agent-update" in error

    async def test_noop_echo_is_treated_as_success(self) -> None:
        """An agent already on target (updater no-op) → succeeded, not a
        10-min wait to timed_out."""
        _dispatch_result.append(
            DispatchUpdateResult(scheduled=True, current_bundle_id="", error=""),
        )
        _poll_states.append(
            ToolkitState(installed_bundle_id="bold", update_status="noop",
                         requested_bundle_id="bnew", update_error=""),
        )
        result = await _run()
        assert result == "succeeded"
        assert _recorded[-1][0] == "succeeded"

    async def test_rolled_back_surfaces_from_agent_echo(self) -> None:
        _dispatch_result.append(DispatchUpdateResult(scheduled=True, current_bundle_id="bold", error=""))
        _poll_states.append(
            ToolkitState(installed_bundle_id="bold", update_status="rolled_back",
                         requested_bundle_id="bnew", update_error="stream did not open"),
        )
        result = await _run()
        assert result == "rolled_back"
        assert _recorded[-1][0] == "rolled_back"
        assert "stream did not open" in _recorded[-1][2]
