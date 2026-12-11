"""Remote toolkit-update workflow (T-VMU).

Fire-and-forget from api-gateway's standpoint: ``orchestrator.UpdateToolkit``
starts this with a deterministic id (``toolkit-update-<vm_id>``) and returns
immediately; the Developer VMs UI polls ``GET /vms`` (which reads
state-service ``developer_vm.update_status``) for progress.

Flow:
  1. ``begin_toolkit_update`` — mark the VM ``updating`` (audited).
  2. ``dispatch_update_toolkit`` — tell the agent to update.  The agent
     drops a request file for the root updater and replies "scheduled";
     a disconnected agent → ``dispatch_failed``.
  3. Poll ``get_vm_toolkit_state`` until the agent re-reports after its
     restart: ``installed_bundle_id == target`` → ``succeeded``;
     ``update_status`` flipped to ``rolled_back`` / ``failed`` (from the
     agent's echoed result) → that terminal status; deadline → ``timed_out``.
  4. ``record_toolkit_update_result`` — write the terminal status (audited).

The confirmation HAS to be the post-restart re-report (not the synchronous
RpcResponse): the agent is restarted out-of-process by the root updater, so
the only durable "it worked" signal is the next ``AgentHello.bundle_id``
landing in state-service.  Every exit path writes a terminal status, so the
UI never spins forever.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared import toolkit_status as ts

    from orchestrator_service.activities.toolkit import (
        DispatchUpdateResult,
        begin_toolkit_update,
        dispatch_update_toolkit,
        get_vm_toolkit_state,
        record_toolkit_update_result,
    )
    from orchestrator_service.failure_messages import human_reason

# Mark-updating + record-result are quick state writes.
_STATE_TIMEOUT = timedelta(seconds=15)
_STATE_RETRY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=5),
)
# Dispatch is a single agent round-trip; don't double-dispatch on flakes.
_DISPATCH_TIMEOUT = timedelta(seconds=40)
_DISPATCH_RETRY = RetryPolicy(maximum_attempts=2)
_POLL_TIMEOUT = timedelta(seconds=15)
_POLL_RETRY = RetryPolicy(maximum_attempts=3)

# How long to wait for the agent to re-report after its restart.  Normal
# path (build venv + restart + reconnect) is well under 90s; the margin
# covers slow VMs.  On timeout the VM self-heals (boot-guard / rollback);
# ``timed_out`` means "we lost visibility", not "bricked".
_REPORT_DEADLINE = timedelta(minutes=10)
# Poll fast for the first window (agent restart+reconnect is normally <90s),
# then back off so a VM that has effectively timed out isn't hammered with
# ~120 state reads over the full deadline.
_POLL_INTERVAL_FAST = timedelta(seconds=5)
_POLL_INTERVAL_SLOW = timedelta(seconds=30)
_POLL_FAST_WINDOW = timedelta(seconds=90)

_ACTOR_SYSTEM = "system"


def _report_deadline_reason(target_bundle_id: str, last_reported: str) -> str:
    """What the deadline establishes, for the person reading ``update_error``, and no more.

    A rollback has its own status and reaches Council as an echo, so the deadline never means one.
    Past it Council knows only what the agent last reported: the update may still be running on a
    slow link (it is allowed far longer than this deadline), or it failed and the agent could not say.
    """
    minutes = int(_REPORT_DEADLINE.total_seconds() // 60)
    return (
        f"the agent did not report bundle {target_bundle_id} within {minutes} minutes; "
        f"it last reported {last_reported or 'no bundle'}. Council cannot see further from here: the update "
        "may still be running, or it failed and the agent could not say so. "
        "On the VM: journalctl -u council-agent-update"
    )


@dataclass
class UpdateToolkitWorkflowInput:
    vm_id: str
    target_bundle_id: str
    actor_id: str = ""


@workflow.defn
class UpdateToolkitWorkflow:
    """Drive a remote toolkit update + await the agent's re-report."""

    @workflow.run
    async def run(self, input: UpdateToolkitWorkflowInput) -> str:
        await workflow.execute_activity(
            begin_toolkit_update,
            args=[input.vm_id, input.target_bundle_id, input.actor_id],
            start_to_close_timeout=_STATE_TIMEOUT,
            retry_policy=_STATE_RETRY,
        )

        # Dispatch the op to the agent.
        try:
            dispatch: DispatchUpdateResult = await workflow.execute_activity(
                dispatch_update_toolkit,
                args=[input.vm_id, input.target_bundle_id],
                start_to_close_timeout=_DISPATCH_TIMEOUT,
                retry_policy=_DISPATCH_RETRY,
            )
        except ActivityError as exc:
            return await self._finish(
                input, ts.DISPATCH_FAILED, "",
                f"dispatch failed: {human_reason(exc)}",
            )

        if not dispatch.scheduled:
            return await self._finish(
                input, ts.DISPATCH_FAILED, "",
                dispatch.error or "agent did not schedule update",
            )
        # Immediate no-op: the agent is already on the target bundle.
        if dispatch.current_bundle_id and dispatch.current_bundle_id == input.target_bundle_id:
            return await self._finish(input, ts.SUCCEEDED, input.target_bundle_id, "")

        status, bundle_id, error = await self._await_report(input)
        return await self._finish(input, status, bundle_id, error)

    async def _await_report(self, input: UpdateToolkitWorkflowInput) -> tuple[str, str, str]:
        """Poll for the post-restart re-report, fast at first, then backing off; what to record."""
        start = workflow.now()
        deadline = start + _REPORT_DEADLINE
        last_reported = ""
        while workflow.now() < deadline:
            elapsed = workflow.now() - start
            interval = (
                _POLL_INTERVAL_FAST if elapsed < _POLL_FAST_WINDOW else _POLL_INTERVAL_SLOW
            )
            await workflow.sleep(interval)
            state = await workflow.execute_activity(
                get_vm_toolkit_state,
                args=[input.vm_id],
                start_to_close_timeout=_POLL_TIMEOUT,
                retry_policy=_POLL_RETRY,
            )
            last_reported = state.installed_bundle_id
            if state.installed_bundle_id == input.target_bundle_id:
                return ts.SUCCEEDED, input.target_bundle_id, ""
            # The agent was already on target (root updater hit its
            # idempotent no-op) — a success the operator should see as such,
            # not a 10-min wait to ``timed_out``.
            if state.update_status == ts.NOOP:
                return ts.SUCCEEDED, input.target_bundle_id, ""
            if state.update_status == ts.ROLLED_BACK:
                return ts.ROLLED_BACK, state.installed_bundle_id, state.update_error or "agent rolled back the update"
            if state.update_status == ts.FAILED:
                return ts.FAILED, "", state.update_error or "agent reported the update failed"

        return ts.TIMED_OUT, "", _report_deadline_reason(input.target_bundle_id, last_reported)

    async def _finish(
        self, input: UpdateToolkitWorkflowInput,
        status: str, bundle_id: str, error: str,
    ) -> str:
        """Write the terminal status and return it as the workflow result."""
        await workflow.execute_activity(
            record_toolkit_update_result,
            args=[input.vm_id, status, bundle_id, error, _ACTOR_SYSTEM],
            start_to_close_timeout=_STATE_TIMEOUT,
            retry_policy=_STATE_RETRY,
        )
        return status
