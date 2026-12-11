"""Periodic sweep that closes analysis rows whose run is not coming back.

The counterpart of ``task_lifecycle_reconciliation``, running the other way
round: that one enumerates Temporal and asks the DB, this one enumerates DB rows
and asks Temporal. A row is what a dead analysis workflow leaves behind, and
until 2026-08-18 nothing ever collected them — thirty-three rows still claimed to
be analysing, the oldest from 2026-07-12, and each one held a nightly-sweep
concurrency slot hostage (``enqueue_and_await_analysis`` waits for a terminal
status).

Thin by design: one activity call, no durable workflow state. A tick that dies is
simply re-attempted by the next one, because the sweep's input is the world's
current state rather than anything this workflow remembers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.analysis_job_reconciliation import (
        RECONCILE_JOBS_BUDGET_S,
        AnalysisJobReconcileResult,
        reconcile_analysis_jobs,
    )


@dataclass
class AnalysisJobReconciliationSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


#: The one allowance this sweep has, shared with the activity's transport
#: deadline. Imported rather than restated: two literals are two caps and they
#: drift (incident b2d6b03a, and the gate in
#: ``tests/unit/test_orchestrator/test_activity_budget_deadlines.py`` compares
#: the objects with ``is``).
_SWEEP_TIMEOUT = timedelta(seconds=RECONCILE_JOBS_BUDGET_S)

#: Retry a couple of times. The sweep is idempotent — a row it already closed is
#: terminal and drops out of the next batch — so a transient Temporal or
#: state-service hiccup is safe to re-attempt.
_SWEEP_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(seconds=30),
)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class AnalysisJobReconciliationSweepWorkflow:
    """Periodic reconciliation of ``analysis_jobs`` against Temporal.

    Fails fast on nondeterminism rather than keeping Temporal's default infinite
    retry (ADR-047 rule 4). It holds no state worth resuming and the schedule
    re-fires it on the next interval, so zombifying would buy nothing and cost
    the thing this sweep exists to provide: a run that silently stops working is
    exactly the failure it is here to catch, and it must not become an instance
    of it.
    """

    @workflow.run
    async def run(
        self, input: AnalysisJobReconciliationSweepInput,
    ) -> AnalysisJobReconcileResult:
        # input currently unused; reserved for future filters.
        _ = input

        result = await workflow.execute_activity(
            reconcile_analysis_jobs,
            start_to_close_timeout=_SWEEP_TIMEOUT,
            retry_policy=_SWEEP_RETRY,
        )
        workflow.logger.info(
            "Analysis-job reconciliation: examined=%d reaped=%d stalled=%d "
            "running=%d queued=%d queue_unreachable=%d uncertain=%d "
            "write_failed=%d",
            result.examined, result.reaped, result.stalled,
            result.skipped_running, result.skipped_queued,
            result.queue_unreachable, result.uncertain, result.write_failed,
        )
        return result
