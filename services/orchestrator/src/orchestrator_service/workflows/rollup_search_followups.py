"""Temporal workflow keeping the search-quality aggregate current (AM-4.1 / AF-5).

Runs hourly via the ``rollup-search-followups`` schedule, registered on orchestrator
startup. Orchestration only — all SQL lives behind telemetry-service's
``RollupSearchFollowups`` RPC, because that service owns the database.

Why a schedule rather than on demand: `mcp_tool_call` is month-partitioned and retention
will drop old partitions. Once a day's raw events are gone, its follow-up rate can never
be computed again, so a gap here is not stale data — it is data that ceases to exist.

Hourly rather than the sibling's fifteen minutes because this is a quality trend, not a
running total, and each pass reconciles whole days: a run missed entirely is made up by
the next one at no cost, since nothing depends on having seen the previous run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.rollup_search_followups import (
        RECONCILE_BUDGET_S,
        rollup_search_followups_activity,
    )


@dataclass
class RollupSearchFollowupsInput:
    """Static input; the schedule reuses it every tick.

    0 takes the server-side default horizon. Days older than it keep the rows they were
    last given, which is deliberate: past that point the aggregate is the only record.
    """

    horizon_days: int = 0


@dataclass
class RollupSearchFollowupsOutput:
    days_reconciled: int = 0


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class RollupSearchFollowupsWorkflow:
    """Reconcile the daily search-quality aggregate; orchestration-only.

    Fails fast on nondeterminism rather than retrying forever (ADR-047 rule 4): this is
    a disposable, idempotent, fixed-id scheduled sweep, and a zombie run of one would
    silently block every later fire.
    """

    @workflow.run
    async def run(
        self, input: RollupSearchFollowupsInput,
    ) -> RollupSearchFollowupsOutput:
        days = await workflow.execute_activity(
            rollup_search_followups_activity,
            args=[input.horizon_days],
            # The same constant the activity derives its transport deadline from, so the
            # two caps in this path cannot drift apart.
            start_to_close_timeout=timedelta(seconds=RECONCILE_BUDGET_S),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        return RollupSearchFollowupsOutput(days_reconciled=days)
