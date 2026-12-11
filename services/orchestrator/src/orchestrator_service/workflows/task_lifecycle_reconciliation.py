"""Periodic sweep that terminates orphaned TaskLifecycleWorkflows (T14.3, KI-2).

When a task row is deleted from state-DB its ``task-lifecycle-<id>``
workflow is not terminated, so it lingers in Temporal as ``Running``
forever. This workflow runs on a Temporal schedule (default hourly,
ENV-GATED OFF — terminating workflows is irreversible) and calls the
``sweep_orphan_task_lifecycle_workflows`` activity, which lists Running
lifecycle workflows and terminates the ones whose task row is gone and
that are older than the orphan-age floor.

Mirrors ``TaskSnapshotCleanupSweepWorkflow`` (T11.5.c.3.a): a thin
single-activity sweep on a periodic schedule. No durable workflow
state — if a tick crashes, the next one re-attempts the full sweep
(self-healing). All the I/O (Temporal visibility + state-DB lookup +
terminate) lives in the activity; the workflow stays trivially
deterministic.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.task_lifecycle_reconciliation import (
        TaskLifecycleReconcileResult,
        sweep_orphan_task_lifecycle_workflows,
    )


@dataclass
class TaskLifecycleReconciliationSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


# A single visibility scan + per-orphan state lookup + terminate. Generous
# timeout: even a large backlog of Running workflows iterates well within it.
_SWEEP_TIMEOUT = timedelta(minutes=5)

# Retry a couple of times — the sweep is idempotent (terminating an
# already-terminated workflow is caught per-workflow and tallied as a
# benign failure, not a crash) so a transient Temporal/state hiccup is
# safe to retry.
_SWEEP_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(seconds=30),
)


# FAIL FAST on a replay mismatch (ADR-047 rule 4) instead of taking Temporal's
# default of retrying the workflow task forever. This workflow runs from a
# SCHEDULE, under a fixed workflow id, so a run stuck re-attempting a
# nondeterministic task blocks every subsequent firing silently — the sweep
# stops and nothing reports it, because from Temporal's side the workflow is
# merely still working. It holds no durable state, so failing costs nothing:
# the next tick re-attempts the whole pass.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class TaskLifecycleReconciliationSweepWorkflow:
    """Periodic termination of orphaned TaskLifecycleWorkflows."""

    @workflow.run
    async def run(
        self, input: TaskLifecycleReconciliationSweepInput,
    ) -> TaskLifecycleReconcileResult:
        # input currently unused; reserved for future filters.
        _ = input

        result = await workflow.execute_activity(
            sweep_orphan_task_lifecycle_workflows,
            start_to_close_timeout=_SWEEP_TIMEOUT,
            retry_policy=_SWEEP_RETRY,
        )
        workflow.logger.info(
            "Lifecycle reconciliation sweep: examined=%d terminated=%d "
            "active=%d young=%d failed=%d",
            result.examined, result.terminated, result.skipped_active,
            result.skipped_young, result.failed,
        )
        return result
