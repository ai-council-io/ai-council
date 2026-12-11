"""Periodic sweep that deletes orphaned task-analysis snapshots (T11.5.c.3.a).

``TaskAnalysisWorkflow`` (T11.5.c.2) stages a multi-MB work-tree tarball on the
shared ``/clones`` volume and removes it in a ``finally`` block. That block is
skipped if the workflow is cancelled or the worker crashes between
snapshot-fetch and cleanup, leaving the tarball orphaned. This workflow runs on
a Temporal schedule (default every 30 min) and calls the
``sweep_orphan_task_snapshots`` activity, which deletes any tarball older than
the configured orphan age and prunes empty per-task directories.

Mirrors the ``DevServerReconciliationSweepWorkflow`` shape (T10.4.c.2.b): a thin
single-activity sweep on a periodic schedule. No durable workflow state — if a
tick crashes, the next one re-attempts the full sweep (self-healing).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.task_analysis import (
        sweep_orphan_task_snapshots,
    )


@dataclass
class TaskSnapshotCleanupSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


@dataclass
class TaskSnapshotCleanupSweepOutput:
    """Sweep telemetry surfaced to operators via Temporal UI."""

    removed_count: int = 0


# The sweep is a single filesystem walk over the staging area. Generous timeout
# — a pathological backlog of thousands of orphans still unlinks well within it.
_SWEEP_TIMEOUT = timedelta(minutes=5)

# Retry a couple of times: the underlying activity is idempotent (deleting an
# already-deleted file is a no-op) so a transient FS hiccup is safe to retry.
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
class TaskSnapshotCleanupSweepWorkflow:
    """Periodic deletion of orphaned task-analysis snapshot tarballs."""

    @workflow.run
    async def run(
        self, input: TaskSnapshotCleanupSweepInput,
    ) -> TaskSnapshotCleanupSweepOutput:
        # input currently unused; reserved for future filters.
        _ = input

        removed = await workflow.execute_activity(
            sweep_orphan_task_snapshots,
            start_to_close_timeout=_SWEEP_TIMEOUT,
            retry_policy=_SWEEP_RETRY,
        )
        workflow.logger.info(
            "Task-snapshot cleanup sweep removed %d orphan tarball(s)", removed,
        )
        return TaskSnapshotCleanupSweepOutput(removed_count=removed)
