"""Temporal workflow for ``task_mr_poll`` sweep (T1.9.b, ADR-024).

A Temporal Schedule (T1.9.c, 2-min interval) fires
``TaskMrPollSweepWorkflow`` which iterates every task in ``status='submitted'``
with a populated ``mr_provider_id``, polls forge-service for the MR's
current state, and — on a merge transition — signals the owning
``TaskLifecycleWorkflow`` so it can advance to ``completed``.

Why one sweep over N per-task workflows
---------------------------------------

Same reasoning as ``ProjectMainPollSweepWorkflow`` (T1.8.b): one
schedule surface, small Temporal history per fire, and the
``TaskLifecycleWorkflow`` is the long-lived state holder — the sweep
just nudges it when a forge-side event happens.

Signal-based fan-out
--------------------

On an ``open → merged`` transition, the sweep calls
``workflow.get_external_workflow_handle`` for
``task-lifecycle-<task_id>`` and sends the ``mr_merged`` signal (defined
in ``TaskLifecycleWorkflow``). The lifecycle workflow's state machine is
the owner of the transition; the sweep is purely a source of
observations.

Other forge-side state transitions (``closed`` / ``locked``) do NOT
signal the lifecycle — ADR-025 explicitly places the ``completed``
transition behind a successful merge, and a closed MR means "task did
not ship". We still persist the new state so the UI can surface it and
an eventual abandon flow can see it; the abandon signal itself is
user-triggered.

State-service ordering
----------------------

For the merged branch the sweep:

1. Signals ``TaskLifecycleWorkflow.mr_merged`` (best-effort; logged on
   failure — the UI still reflects the merged state via the column
   write below).
2. Persists ``mr_state='merged'`` + ``mr_last_polled_at`` via ``SetTaskMR``.

Signal-before-write ordering mirrors T1.8.b (trigger-before-watermark):
a crash between the signal and the write leaves the watermark at the
old state so the next sweep retries the signal idempotently (Temporal
signals are at-least-once; the lifecycle workflow's ``mr_merged`` flag
is sticky so re-signalling is a no-op).

Failure isolation
-----------------

Per-task forge failures land inside ``poll_task_mr_state`` (it swallows
forge outages and surfaces them as ``result.error``). Signal-send and
state-service-write failures are caught at the sweep level so one bad
task cannot poison the others — same pattern as the project poll
sweep.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.task_mr_poll import (
        SubmittedTaskToPoll,
        TaskMrPollResult,
        list_submitted_tasks_for_poll,
        poll_task_mr_state,
        set_task_mr_after_poll,
    )
    from orchestrator_service.task_ids import task_workflow_id


_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
_POLL_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_attempts=2,
)


# Signal name on ``TaskLifecycleWorkflow`` — must match the method name
# used with ``@workflow.signal`` in workflows/task_lifecycle.py.  A unit
# test enforces equality with ``TaskLifecycleWorkflow.mr_merged.__name__``
# so a silent rename breaks the build instead of this sweep.
_MR_MERGED_SIGNAL = "mr_merged"


@dataclass
class TaskMrPollSweepInput:
    """Reserved for future per-run options (e.g. task allowlist)."""


@dataclass
class TaskMrPollSweepOutput:
    tasks_considered: int = 0
    # Tasks whose forge-side state was observed this sweep (excludes
    # rows where the forge call errored out).
    tasks_polled: int = 0
    # Tasks where the observed state differed from the stored state.
    state_transitions: int = 0
    # Tasks where the observation was ``merged`` and a signal was sent
    # to the lifecycle workflow.
    mr_merged_signals_sent: int = 0
    # Tasks where the state-service write succeeded.
    state_writes_succeeded: int = 0
    # Task IDs whose sweep step raised; collected for observability.
    failed_task_ids: list[str] = field(default_factory=list)


# Fail-fast on nondeterministic replay — same reasoning as
# ``ProjectMainPollSweepWorkflow``: fixed-id scheduled sweep, stateless and
# idempotent; a stuck retry loop would silently block all future fires.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class TaskMrPollSweepWorkflow:
    """Once-per-schedule sweep across every submitted+MR-bearing task."""

    @workflow.run
    async def run(
        self,
        inp: TaskMrPollSweepInput,
    ) -> TaskMrPollSweepOutput:
        _ = inp  # reserved

        output = TaskMrPollSweepOutput()

        tasks: list[SubmittedTaskToPoll] = await workflow.execute_activity(
            list_submitted_tasks_for_poll,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
        output.tasks_considered = len(tasks)

        # Timestamp every ``SetTaskMR`` write with the same workflow-now
        # so downstream telemetry can correlate "rows touched in this
        # sweep".  ``workflow.now()`` is replay-safe.
        polled_at_unix = int(workflow.now().timestamp())

        for task in tasks:
            try:
                await self._sweep_one(task, output, polled_at_unix)
            except Exception as exc:  # noqa: BLE001 — sweep-level isolation
                workflow.logger.error(
                    "Task MR sweep: task %s aborted with %r",
                    task.task_id,
                    exc,
                )
                output.failed_task_ids.append(task.task_id)
        return output

    async def _sweep_one(
        self,
        task: SubmittedTaskToPoll,
        output: TaskMrPollSweepOutput,
        polled_at_unix: int,
    ) -> None:
        if task.repo_mrs:
            await self._sweep_one_multi(task, output, polled_at_unix)
            return
        poll: TaskMrPollResult = await workflow.execute_activity(
            poll_task_mr_state,
            task,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_POLL_RETRY,
        )

        if poll.error:
            # Forge outage already logged in the activity; skip the
            # timestamp write so we don't create a false impression that
            # we have a fresh read. The next sweep will retry.
            return

        output.tasks_polled += 1

        if poll.state_changed:
            output.state_transitions += 1
            if (
                poll.new_state == "merged"
                and await self._signal_mr_merged(task.task_id)
            ):
                output.mr_merged_signals_sent += 1
        # Even when nothing changed we still stamp ``mr_last_polled_at``
        # so operator dashboards can spot rows that haven't been polled
        # in a long time (stuck sweep / forge outage).  Empty ``new_state``
        # means "leave the column unchanged" per SetTaskMR contract.
        mr_state_to_write = poll.new_state if poll.state_changed else ""
        updated = await workflow.execute_activity(
            set_task_mr_after_poll,
            args=[task.task_id, mr_state_to_write, polled_at_unix],
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=_STATE_RETRY,
        )
        if updated:
            output.state_writes_succeeded += 1
        else:
            # Benign race — task deleted between listing and write.
            workflow.logger.info(
                "Task MR sweep: set_task_mr no-op for %s (deleted mid-sweep)",
                task.task_id,
            )


    async def _sweep_one_multi(
        self,
        task: SubmittedTaskToPoll,
        output: TaskMrPollSweepOutput,
        polled_at_unix: int,
    ) -> None:
        """Poll every repository MR of a multi-repo task (ADR-046, M5.4).

        Completion policy: the ``mr_merged`` lifecycle signal fires only
        when EVERY repo MR is observed merged. A forge outage on any
        single MR leaves that repo's stored state untouched (retried next
        sweep) but does not block polling the others.
        """
        from orchestrator_service.activities.task_mr_poll import RepoMrToPoll

        observed: dict[str, str] = {}
        any_polled = False
        for repo_mr in task.repo_mrs:
            per_repo_view = SubmittedTaskToPoll(
                task_id=task.task_id,
                user_id=task.user_id,
                provider=repo_mr.provider,
                provider_repo_id=repo_mr.provider_repo_id,
                mr_provider_id=repo_mr.mr_provider_id,
                mr_state=repo_mr.mr_state,
            )
            poll: TaskMrPollResult = await workflow.execute_activity(
                poll_task_mr_state,
                per_repo_view,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=_POLL_RETRY,
            )
            if poll.error:
                observed[repo_mr.repo_name] = repo_mr.mr_state
                continue
            any_polled = True
            new_state = poll.new_state if poll.state_changed else repo_mr.mr_state
            observed[repo_mr.repo_name] = new_state
            if poll.state_changed:
                output.state_transitions += 1
            await workflow.execute_activity(
                set_task_mr_after_poll,
                args=[
                    task.task_id,
                    poll.new_state if poll.state_changed else "",
                    polled_at_unix,
                    repo_mr.repo_name,
                ],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=_STATE_RETRY,
            )
            output.state_writes_succeeded += 1
        if any_polled:
            output.tasks_polled += 1
        all_merged = bool(observed) and all(
            state == "merged" for state in observed.values()
        )
        if all_merged and await self._signal_mr_merged(task.task_id):
            output.mr_merged_signals_sent += 1
        _ = RepoMrToPoll  # imported for type parity; used by tests

    async def _signal_mr_merged(self, task_id: str) -> bool:
        """Best-effort signal to ``TaskLifecycleWorkflow``.

        Returns True on success.  A failure is logged and the sweep
        continues — the column write that follows still reflects
        ``mr_state='merged'``, and the next sweep tick will re-attempt
        the signal (sticky flag on the lifecycle side makes repeats a
        no-op).
        """
        workflow_id = task_workflow_id(task_id)
        try:
            handle = workflow.get_external_workflow_handle(workflow_id)
            await handle.signal(_MR_MERGED_SIGNAL)
        except Exception as exc:  # noqa: BLE001 — sweep must not fail
            workflow.logger.error(
                "Task MR sweep: signal mr_merged failed for %s: %s",
                task_id, exc,
            )
            return False
        return True
