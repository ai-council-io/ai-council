"""Periodic sweep that terminates analysis queues whose project is gone (ADR-164).

Deleting a project never reaches Temporal, so its immortal ``analysis-queue-<project_id>`` workflow
(ADR-052) waited forever — 166 of 194 running queues on the local stand, 2026-09-24. This workflow
runs on a Temporal schedule (hourly, ON by default) and calls ``sweep_orphan_analysis_queues``,
which terminates a queue only when its project row is absent, it is older than the age floor, and
it holds no job. What the sweep does NOT do is said first in its activity's docstring.

A thin single-activity sweep, like ``TaskLifecycleReconciliationSweepWorkflow``: no durable state,
all I/O in the activity, so a crashed tick costs nothing — the next one re-attempts the whole pass.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.analysis_queue_reconciliation import (
        AnalysisQueueReconcileResult,
        sweep_orphan_analysis_queues,
    )


@dataclass
class AnalysisQueueReconciliationSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


# One visibility scan, then per queue one state lookup and at most one query and one terminate.
# Generous: a backlog of a few hundred queues iterates well within it.
_SWEEP_TIMEOUT = timedelta(minutes=5)

# The sweep is idempotent (terminating an already-closed queue is caught per queue and tallied),
# so a transient Temporal or state-service hiccup is safe to retry.
_SWEEP_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(seconds=30),
)


# FAIL FAST on a replay mismatch (ADR-047 rule 4): this workflow runs from a SCHEDULE under a fixed
# id, so a run stuck re-attempting a nondeterministic task would silently block every later firing.
# It holds no durable state, so failing costs nothing — the next tick re-attempts the whole pass.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class AnalysisQueueReconciliationSweepWorkflow:
    """Periodic termination of analysis queues whose project row is gone."""

    @workflow.run
    async def run(self, input: AnalysisQueueReconciliationSweepInput) -> AnalysisQueueReconcileResult:
        _ = input  # reserved for future filters
        result = await workflow.execute_activity(
            sweep_orphan_analysis_queues,
            start_to_close_timeout=_SWEEP_TIMEOUT,
            retry_policy=_SWEEP_RETRY,
        )
        workflow.logger.info(
            "Analysis-queue reconciliation sweep: examined=%d terminated=%d live=%d busy=%d "
            "uncertain=%d",
            result.examined, result.terminated, result.skipped_live, result.skipped_busy,
            result.uncertain,
        )
        return result
