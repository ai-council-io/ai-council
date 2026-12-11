"""Temporal workflow that keeps `knowledge_access_daily` current (AM-2.3.b).

Runs every 15 minutes via the ``rollup-knowledge-access`` schedule, registered on
orchestrator startup. Orchestration only — all SQL lives behind telemetry-service's
``RollupKnowledgeAccess`` RPC, because that service owns the database.

Why it must run on a schedule rather than on demand: `mcp_tool_call` is
month-partitioned and retention will drop old partitions. The aggregate is the only
place the access history survives, so a gap in the rollup is not "stale data" — it
is data that can never be recovered once the partition holding it is gone.

Fifteen minutes rather than the sibling's hour because curation reads this aggregate
on demand and a fresher number costs little: a pass whose fingerprints all match does
two grouped counts and stops.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.rollup_knowledge_access import (
        RECONCILE_BUDGET_S,
        rollup_knowledge_access_activity,
    )


@dataclass
class RollupKnowledgeAccessInput:
    """Static input; the schedule reuses it every tick.

    0 takes the server-side default horizon. Days older than it keep the rows they
    were last given, which is deliberate: past that point the aggregate is the only
    record.
    """

    horizon_days: int = 0


@dataclass
class RollupKnowledgeAccessOutput:
    days_reconciled: int = 0


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class RollupKnowledgeAccessWorkflow:
    """Reconcile the daily access aggregate; orchestration-only.

    Fails fast on nondeterminism rather than retrying forever (ADR-047 rule 4): this
    is a disposable, idempotent, fixed-id scheduled sweep, and a zombie run of one
    would silently block every later fire.
    """

    @workflow.run
    async def run(
        self, input: RollupKnowledgeAccessInput,
    ) -> RollupKnowledgeAccessOutput:
        days = await workflow.execute_activity(
            rollup_knowledge_access_activity,
            args=[input.horizon_days],
            # The same constant the activity derives its transport deadline from, so
            # the two caps in this path cannot drift apart.
            start_to_close_timeout=timedelta(seconds=RECONCILE_BUDGET_S),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        return RollupKnowledgeAccessOutput(days_reconciled=days)
