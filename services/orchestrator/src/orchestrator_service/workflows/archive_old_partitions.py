"""Temporal workflow that ages out raw telemetry partitions (AF-95).

Runs daily via the ``archive-old-partitions`` schedule, registered on orchestrator
startup. Orchestration only — the DROP and its journal row live behind
telemetry-service's ``ArchiveOldPartitions`` RPC, because that service owns the
database.

Why it must exist at all: migration 001 announced an ``ArchiveOldPartitionsWorkflow``
"in the orchestrator (phase 0.F)" and nobody wrote it, so nothing has ever removed a
partition. Meanwhile every aggregate downstream is built on the premise that something
does — `knowledge_access_daily` exists *because* "the source is destroyed on a
schedule". The premise is now true.

Daily rather than the rollups' minutes: the unit of work is a whole month, so a missed
tick costs nothing but a day of extra storage, and the next pass takes the same
partitions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.archive_old_partitions import (
        ARCHIVE_PARTITIONS_BUDGET_S,
        archive_old_partitions_activity,
    )


@dataclass
class ArchiveOldPartitionsInput:
    """Static input; the schedule reuses it every tick.

    0 takes the server's configured window (``AI_COUNCIL_TELEMETRY_RETENTION_MONTHS``),
    which is where an operator should change it — a value pinned here would live in
    Temporal's own database as a workflow argument and only reach installs created
    after the change (the AF-88 mine).
    """

    retention_months: int = 0


@dataclass
class ArchiveOldPartitionsOutput:
    partitions_archived: int = 0


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ArchiveOldPartitionsWorkflow:
    """Drop raw partitions past the retention window; orchestration-only.

    Fails fast on nondeterminism rather than retrying forever (ADR-047 rule 4): this
    is a disposable, idempotent, fixed-id scheduled sweep, and a zombie run of one
    would silently block every later fire.
    """

    @workflow.run
    async def run(
        self, input: ArchiveOldPartitionsInput,
    ) -> ArchiveOldPartitionsOutput:
        archived = await workflow.execute_activity(
            archive_old_partitions_activity,
            args=[input.retention_months],
            # The same constant the activity derives its transport deadline from, so
            # the two caps in this path cannot drift apart.
            start_to_close_timeout=timedelta(seconds=ARCHIVE_PARTITIONS_BUDGET_S),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        return ArchiveOldPartitionsOutput(partitions_archived=archived)
