from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import uvicorn
from ai_council_shared.extensions import load_extension
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.service import RPCError, RPCStatusCode

from orchestrator_service.config import settings
from orchestrator_service.extension import OrchestratorExtension
from orchestrator_service.health import router as health_router
from orchestrator_service.health import set_temporal_client
from orchestrator_service.schedule_liveness import watch_schedule_liveness
from orchestrator_service.schedule_registration import ensure_schedule, remove_switched_off_schedule
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.worker import build_worker
from orchestrator_service.workflows.analysis_job_reconciliation import (
    AnalysisJobReconciliationSweepWorkflow,
)
from orchestrator_service.workflows.analysis_queue_reconciliation import (
    AnalysisQueueReconciliationSweepInput,
    AnalysisQueueReconciliationSweepWorkflow,
)
from orchestrator_service.workflows.branch_overlay_sweep import (
    BranchOverlaySweepInput,
    BranchOverlaySweepWorkflow,
)
from orchestrator_service.workflows.claim_review_sweep import (
    ClaimReviewSweepInput,
    ClaimReviewSweepWorkflow,
)
from orchestrator_service.workflows.knowledge_review import (
    KnowledgeReviewDispatchInput,
    KnowledgeReviewDispatchWorkflow,
)
from orchestrator_service.workflows.project_purge import (
    ORPHAN_DATA_SWEEP_SCHEDULE_ID,
    OrphanDataSweepInput,
    OrphanDataSweepWorkflow,
)
from orchestrator_service.workflows.vector_reconcile import (
    VECTOR_INDEX_RECONCILE_SCHEDULE_ID,
    VectorIndexReconcileInput,
    VectorIndexReconcileWorkflow,
)

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Create FastAPI application for health endpoints."""
    app = FastAPI(
        title="Orchestrator Service",
        description="Analysis orchestrator (Temporal)",
        version="0.1.0",
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app




async def serve_http() -> None:
    """Start the HTTP server for health endpoints."""
    app = create_app()
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=settings.http_port,
        log_level="info",
    )
    server = uvicorn.Server(config)
    await server.serve()


CLOSE_STALE_SESSIONS_SCHEDULE_ID = "close-stale-sessions"
ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID = "rollup-knowledge-access"
ROLLUP_SEARCH_FOLLOWUPS_SCHEDULE_ID = "rollup-search-followups"
ARCHIVE_OLD_PARTITIONS_SCHEDULE_ID = "archive-old-partitions"


async def ensure_close_stale_sessions_schedule(client: Client) -> None:
    """Auto-create the close-stale-sessions schedule (every 15 min).

    Registered through :func:`ensure_schedule`, so a restart is safe and a change
    to the definition below actually reaches an install that already has it.
    """
    from orchestrator_service.workflows.close_stale_sessions import (
        CloseStaleSessionsInput,
        CloseStaleSessionsWorkflow,
    )

    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            CloseStaleSessionsWorkflow.run,
            CloseStaleSessionsInput(inactivity_minutes=60),
            id=f"{CLOSE_STALE_SESSIONS_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=["*/15 * * * *"]),
    )
    await ensure_schedule(client, CLOSE_STALE_SESSIONS_SCHEDULE_ID, schedule)


async def ensure_rollup_knowledge_access_schedule(client: Client) -> None:
    """Auto-create the knowledge-access rollup schedule (every 15 min).

    Idempotent in the same way as the sweeper above, and for the same reason: the
    orchestrator restarts freely and must not need manual cleanup, while an
    operator's pause or edit in the Temporal UI must survive a restart.

    Why it must be scheduled at all: `mcp_tool_call` is month-partitioned and
    retention will drop old partitions. The aggregate is the only place the access
    history survives, so a gap in the rollup is not stale data — it is data that
    cannot be recovered once the partition holding it is gone. Fifteen minutes is
    far tighter than the monthly partition boundary, so a missed tick is caught
    long before anything is at risk.
    """
    from orchestrator_service.workflows.rollup_knowledge_access import (
        RollupKnowledgeAccessInput,
        RollupKnowledgeAccessWorkflow,
    )

    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            RollupKnowledgeAccessWorkflow.run,
            RollupKnowledgeAccessInput(),
            id=f"{ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=["*/15 * * * *"]),
    )
    await ensure_schedule(client, ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID, schedule)


async def ensure_rollup_search_followups_schedule(client: Client) -> None:
    """Auto-create the search-quality reconcile schedule (hourly).

    Idempotent for the same reason as its neighbours: the orchestrator restarts freely
    and must not need manual cleanup, while an operator's pause or edit in the Temporal
    UI must survive a restart.

    Why it must be scheduled at all: `mcp_tool_call` is month-partitioned, and once a
    day's raw events are dropped its follow-up rate can never be computed again. Hourly
    rather than the sibling's fifteen minutes because each pass reconciles whole days,
    so a missed tick costs nothing — the next one recomputes the same days and writes
    the same numbers.
    """
    from orchestrator_service.workflows.rollup_search_followups import (
        RollupSearchFollowupsInput,
        RollupSearchFollowupsWorkflow,
    )

    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            RollupSearchFollowupsWorkflow.run,
            RollupSearchFollowupsInput(),
            id=f"{ROLLUP_SEARCH_FOLLOWUPS_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=["7 * * * *"]),
    )
    await ensure_schedule(client, ROLLUP_SEARCH_FOLLOWUPS_SCHEDULE_ID, schedule)


async def ensure_archive_old_partitions_schedule(client: Client) -> None:
    """Auto-create the telemetry retention schedule (daily, AF-95).

    Idempotent for the same reason as its neighbours, and by the same helper: an
    operator's pause or edit in the Temporal UI must survive an orchestrator restart
    while a changed cron must actually reach an existing install (AF-88).

    Why it must be scheduled at all: migration 001 announced this workflow "in the
    orchestrator (phase 0.F)" and it was never written, so `mcp_tool_call` and
    `client_hook_event` have grown without bound while every aggregate downstream is
    built on the premise that old partitions go away.

    Daily, and at 03:40 rather than on the hour: the unit of work is a whole month, so
    a missed tick costs a day of storage and nothing else — and an off-peak minute
    that no other schedule already occupies keeps the COUNT(*) it takes before each
    DROP away from the fifteen-minute rollups.
    """
    from orchestrator_service.workflows.archive_old_partitions import (
        ArchiveOldPartitionsInput,
        ArchiveOldPartitionsWorkflow,
    )

    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            ArchiveOldPartitionsWorkflow.run,
            ArchiveOldPartitionsInput(),
            id=f"{ARCHIVE_OLD_PARTITIONS_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=["40 3 * * *"]),
    )
    await ensure_schedule(client, ARCHIVE_OLD_PARTITIONS_SCHEDULE_ID, schedule)


DEV_SERVER_RECONCILIATION_SCHEDULE_ID = "dev-server-reconciliation"

TASK_MR_POLL_SCHEDULE_ID = "task-mr-poll"

PROJECT_MAIN_POLL_SCHEDULE_ID = "project-main-poll"
TICKET_SOURCE_POLL_SCHEDULE_ID = "ticket-source-poll"
KNOWLEDGE_SEED_SCHEDULE_ID = "knowledge-seed-sweep"

# Schedule ids that older deployments created through the (since removed)
# temporal-init CLI stanzas. They must be deleted, not just abandoned:
# ``task-mr-poll-sweep`` shipped enabled-by-default alongside the code-side
# ``task-mr-poll`` schedule, so both fired ``TaskMrPollSweepWorkflow`` and the
# forge was polled twice per interval. Removing the stanza from
# docker-compose does not touch already-created schedules — the orchestrator
# cleans them up on startup instead of requiring manual Temporal surgery.
LEGACY_SCHEDULE_IDS = (
    "task-mr-poll-sweep",
    "project-main-poll-sweep",
    # Retired 2026-09-22 with WeeklyTelemetryReportWorkflow. Its schedule passed project_id "",
    # so 21 reports sat in a knowledge base no project owns and no reader could reach; the funnel
    # they froze is on MCP Live, computed from events kept 15 months. Left in place, the
    # schedule would keep starting a workflow type no worker registers any more.
    "weekly-telemetry-report",
    # Retired 2026-10-07 with KnowledgeCuratorSweepWorkflow and the contradiction judge (KC-2.21,
    # owner decision KC-D7): a new entry resembling another is a review pair task now (KC-2.20).
    # Left in place, the schedule would keep starting a workflow type no worker registers any more.
    "knowledge-curator-sweep",
    # Retired 2026-10-28 with RefreshPricingTableWorkflow: the product keeps no prices (owner decision,
    # knowledge/decision/504bfc4e910c410599ed3b153eea3795). Left in place, the schedule would keep
    # starting a workflow type no worker registers any more.
    "refresh-pricing-table",
)


async def delete_legacy_schedules(client: Client) -> None:
    """Best-effort one-shot deletion of CLI-era schedule ids (see above).

    NOT_FOUND is the steady state after the first cleanup. Any other failure
    is logged and swallowed — orchestrator boot must never hinge on cleanup.
    """
    for schedule_id in LEGACY_SCHEDULE_IDS:
        try:
            await client.get_schedule_handle(schedule_id).delete()
            logger.info("Deleted legacy Temporal schedule: %s", schedule_id)
        except RPCError as err:
            if err.status == RPCStatusCode.NOT_FOUND:
                logger.debug("Legacy schedule already absent: %s", schedule_id)
            else:
                logger.warning(
                    "Could not delete legacy schedule %s: %s", schedule_id, err,
                )
        except Exception as exc:
            logger.warning(
                "Could not delete legacy schedule %s: %s", schedule_id, exc,
            )


TASK_SNAPSHOT_CLEANUP_SCHEDULE_ID = "task-snapshot-cleanup"
REVIEW_MATERIAL_CLEANUP_SCHEDULE_ID = "review-material-cleanup"
MR_REVIEW_SWEEP_SCHEDULE_ID = "mr-review-sweep"
TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID = "task-lifecycle-reconciliation"
ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID = "analysis-queue-reconciliation"
ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID = "analysis-job-reconciliation"
CLAIM_REVIEW_SWEEP_SCHEDULE_ID = "claim-review-sweep"
KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID = "knowledge-review-dispatch"


async def ensure_task_mr_poll_schedule(client: Client) -> None:
    """Auto-create the task MR-status poll sweep schedule (T1.9.c, ADR-024).

    Sweeps every ``submitted``-status task with an attached MR id and
    asks forge-service for the current MR state; flips ``mr_state`` and
    sends ``mr_merged`` lifecycle signals on merge. Without this
    schedule the workspace UI never observes operator-side MR merges,
    so the task never transitions ``submitted → completed``.

    Registered through :func:`ensure_schedule`.
    Like the other ``ensure_*_schedule`` helpers we do NOT update an
    existing schedule's spec — operators can pause/edit through the
    Temporal UI without our restart wiping it.
    """
    from orchestrator_service.workflows.task_mr_poll import (
        TaskMrPollSweepInput,
        TaskMrPollSweepWorkflow,
    )

    interval = timedelta(seconds=settings.task_mr_poll_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            TaskMrPollSweepWorkflow.run,
            TaskMrPollSweepInput(),
            id=f"{TASK_MR_POLL_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, TASK_MR_POLL_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_dev_server_reconciliation_schedule(client: Client) -> None:
    """Auto-create the dev-server reconciliation sweep schedule (T10.4.c.2.b).

    Registered through :func:`ensure_schedule`.

    Uses ``ScheduleIntervalSpec`` (not cron) so the interval can be
    sub-minute when the operator dials it down — cron's per-minute
    minimum is too coarse for a foundation that may need 10-30 second
    reactivity for UI-visible state flips.
    """
    from orchestrator_service.workflows.dev_server_reconciliation import (
        DevServerReconciliationSweepInput,
        DevServerReconciliationSweepWorkflow,
    )

    interval = timedelta(
        seconds=settings.dev_server_reconciliation_interval_seconds,
    )
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            DevServerReconciliationSweepWorkflow.run,
            DevServerReconciliationSweepInput(),
            id=f"{DEV_SERVER_RECONCILIATION_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, DEV_SERVER_RECONCILIATION_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_task_snapshot_cleanup_schedule(client: Client) -> None:
    """Auto-create the orphan task-snapshot cleanup schedule (T11.5.c.3.a).

    Registered through :func:`ensure_schedule`. Always created (not env-gated):
    the sweep is harmless
    by construction — it only deletes tarballs older than the orphan age, which
    can never belong to an in-flight run.
    """
    from orchestrator_service.workflows.task_snapshot_cleanup import (
        TaskSnapshotCleanupSweepInput,
        TaskSnapshotCleanupSweepWorkflow,
    )

    interval = timedelta(
        seconds=settings.task_snapshot_cleanup_interval_seconds,
    )
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            TaskSnapshotCleanupSweepWorkflow.run,
            TaskSnapshotCleanupSweepInput(),
            id=f"{TASK_SNAPSHOT_CLEANUP_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, TASK_SNAPSHOT_CLEANUP_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_review_material_cleanup_schedule(client: Client) -> None:
    """Auto-create the stale review-material cleanup schedule (5.M.3).

    Registered through :func:`ensure_schedule`. Always created (not env-gated):
    the material root is a CACHE of the remote, so the worst a wrong deletion
    costs is one re-fetch — and the activity floors its own max age at the
    longest review run a deployment can produce, so a live reviewer's material
    is out of reach whatever the setting says.
    """
    from orchestrator_service.workflows.review_material_cleanup import (
        ReviewMaterialCleanupSweepInput,
        ReviewMaterialCleanupSweepWorkflow,
    )

    interval = timedelta(
        seconds=settings.review_material_cleanup_interval_seconds,
    )
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            ReviewMaterialCleanupSweepWorkflow.run,
            ReviewMaterialCleanupSweepInput(),
            id=f"{REVIEW_MATERIAL_CLEANUP_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, REVIEW_MATERIAL_CLEANUP_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_mr_review_sweep_schedule(client: Client) -> None:
    """Auto-create the merge-request review sweep schedule (step 6).

    Registered through :func:`ensure_schedule`. Deliberately NOT env-gated, and
    the reason is that a flag here would be a SECOND switch for one decision.

    The sweep is self-gating: it acts only on projects whose owner turned merge-
    request watching on, so on a deployment where nobody has, every tick lists
    zero projects and does nothing. An `AI_COUNCIL_MR_REVIEW_SWEEP_ENABLED`
    would therefore not protect anything — it would only create the state where
    a person switches watching on in the UI, sees it accepted, and nothing ever
    happens because a variable they cannot see is false. That is the shape the
    reachability convention exists to prevent: a capability whose acceptance
    criterion cannot pass on the configuration the product ships.

    What the sweep DOES cost when somebody switches it on is model time, and the
    bound on that is `mr_watch_enabled_at` — merge requests opened before the
    switch are out of the window — not a deployment-wide flag.
    """
    from orchestrator_service.workflows.mr_review_sweep import (
        MrReviewSweepInput,
        MrReviewSweepWorkflow,
    )

    interval = timedelta(seconds=settings.mr_review_sweep_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            MrReviewSweepWorkflow.run,
            MrReviewSweepInput(),
            id=f"{MR_REVIEW_SWEEP_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, MR_REVIEW_SWEEP_SCHEDULE_ID, schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_task_lifecycle_reconciliation_schedule(client: Client) -> None:
    """Create the orphan-lifecycle-workflow reconciliation schedule (T14.3, KI-2).

    Created unless ``AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED=false`` —
    ON by default since ADR-145. It used to ship off ("deploy, then enable"),
    and nobody enabled it: 2026-09-23 the local stand held 258 orphans and
    production 1, because deleting a task or a project never ends its
    workflow and this sweep is the only thing that does. The sweep TERMINATES
    workflows, an irreversible action, so what makes it safe is the double gate
    in the activity (the task row is ABSENT — state-service said NOT_FOUND —
    AND the workflow is older than the age floor), not a switch nobody flips.
    The flag stays as an operator's emergency brake. Registered through
    :func:`ensure_schedule`.
    """
    if not settings.task_lifecycle_reconciliation_enabled:
        await remove_switched_off_schedule(
            client, TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID,
            "AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED",
        )
        return

    from orchestrator_service.workflows.task_lifecycle_reconciliation import (
        TaskLifecycleReconciliationSweepInput,
        TaskLifecycleReconciliationSweepWorkflow,
    )

    interval = timedelta(
        seconds=settings.task_lifecycle_reconciliation_interval_seconds,
    )
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            TaskLifecycleReconciliationSweepWorkflow.run,
            TaskLifecycleReconciliationSweepInput(),
            id=f"{TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, TASK_LIFECYCLE_RECONCILIATION_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_analysis_queue_reconciliation_schedule(client: Client) -> None:
    """Create the orphan analysis-queue reconciliation schedule (ADR-164).

    Created unless ``AI_COUNCIL_ANALYSIS_QUEUE_RECONCILIATION_ENABLED=false`` — ON by default from
    the start, because a backstop shipped off cleans nothing (ADR-145). Deleting a project never
    ends its immortal ``analysis-queue-<project_id>`` workflow (ADR-052), and this sweep is the only
    thing that does. It TERMINATES, so what makes it safe is the triple gate in the activity —
    project row ABSENT, queue older than the floor, queue holding no job — not the switch; ``false``
    removes the schedule and stays an operator's emergency brake. Registered through
    :func:`ensure_schedule`.
    """
    if not settings.analysis_queue_reconciliation_enabled:
        await remove_switched_off_schedule(
            client, ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID,
            "AI_COUNCIL_ANALYSIS_QUEUE_RECONCILIATION_ENABLED",
        )
        return

    interval = timedelta(seconds=settings.analysis_queue_reconciliation_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            AnalysisQueueReconciliationSweepWorkflow.run,
            AnalysisQueueReconciliationSweepInput(),
            id=f"{ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, ANALYSIS_QUEUE_RECONCILIATION_SCHEDULE_ID, schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_claim_review_sweep_schedule(client: Client) -> None:
    """Create the knowledge-review sweep schedule (ADR-195, KC-2.3).

    Created unless ``AI_COUNCIL_CLAIM_REVIEW_SWEEP_ENABLED=false`` — ON by default (R-KR-37): review
    is raised by this sweep and by nothing else, so an install that never switches it on never
    reviews its knowledge. It writes requests only, keyed by the state they describe, so a repeated
    firing raises nothing twice. ``false`` removes the schedule. Registered through
    :func:`ensure_schedule`.
    """
    if not settings.claim_review_sweep_enabled:
        await remove_switched_off_schedule(
            client, CLAIM_REVIEW_SWEEP_SCHEDULE_ID, "AI_COUNCIL_CLAIM_REVIEW_SWEEP_ENABLED",
        )
        return

    interval = timedelta(seconds=settings.claim_review_sweep_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            ClaimReviewSweepWorkflow.run,
            ClaimReviewSweepInput(),
            id=f"{CLAIM_REVIEW_SWEEP_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, CLAIM_REVIEW_SWEEP_SCHEDULE_ID, schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_knowledge_review_dispatch_schedule(client: Client) -> None:
    """Create the knowledge-review dispatch schedule (ADR-195, KC-2.4).

    Created unless ``AI_COUNCIL_KNOWLEDGE_REVIEW_DISPATCH_ENABLED=false`` — ON by default
    (R-KR-37): the hourly sweep only raises review requests, and without this nothing ever takes
    them to the reviewer. A firing that finds its predecessor's runs still going is skipped (the
    schedule's default overlap policy), so the runs in flight never exceed one firing's worth.
    ``false`` removes the schedule. Registered through :func:`ensure_schedule`.
    """
    if not settings.knowledge_review_dispatch_enabled:
        await remove_switched_off_schedule(
            client, KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID,
            "AI_COUNCIL_KNOWLEDGE_REVIEW_DISPATCH_ENABLED",
        )
        return

    interval = timedelta(seconds=settings.knowledge_review_dispatch_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            KnowledgeReviewDispatchWorkflow.run,
            KnowledgeReviewDispatchInput(),
            id=f"{KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, KNOWLEDGE_REVIEW_DISPATCH_SCHEDULE_ID, schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_orphan_data_sweep_schedule(client: Client) -> None:
    """Create the orphan project-data report schedule (ADR-180).

    Created unless ``AI_COUNCIL_ORPHAN_DATA_SWEEP_ENABLED=false`` — ON by default, because a
    report nobody switches on reports nothing (ADR-145). It DELETES NOTHING: it writes what it
    found, with a verdict per scope, where System Health reads it; a purge is a person's click
    that re-checks every condition. ``false`` removes the schedule. Registered through
    :func:`ensure_schedule`.
    """
    if not settings.orphan_data_sweep_enabled:
        await remove_switched_off_schedule(
            client, ORPHAN_DATA_SWEEP_SCHEDULE_ID, "AI_COUNCIL_ORPHAN_DATA_SWEEP_ENABLED",
        )
        return

    interval = timedelta(seconds=settings.orphan_data_sweep_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            OrphanDataSweepWorkflow.run,
            OrphanDataSweepInput(),
            id=f"{ORPHAN_DATA_SWEEP_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, ORPHAN_DATA_SWEEP_SCHEDULE_ID, schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_vector_index_reconcile_schedule(client: Client) -> None:
    """Create the vector index reconcile schedule (ADR-191).

    Created unless ``AI_COUNCIL_VECTOR_INDEX_RECONCILE_ENABLED=false`` — ON by default, because an
    index nobody reconciles keeps every orphan forever (ADR-145): measured 2026-09-30, 38 of
    383 530 points named no node and no writer would ever remove them. A pass removes only points
    graph-service twice answers have no source, and records itself where System Health reads it.
    ``false`` removes the schedule. Registered through :func:`ensure_schedule`.
    """
    if not settings.vector_index_reconcile_enabled:
        await remove_switched_off_schedule(
            client, VECTOR_INDEX_RECONCILE_SCHEDULE_ID, "AI_COUNCIL_VECTOR_INDEX_RECONCILE_ENABLED",
        )
        return

    interval = timedelta(seconds=settings.vector_index_reconcile_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            VectorIndexReconcileWorkflow.run,
            VectorIndexReconcileInput(),
            id=f"{VECTOR_INDEX_RECONCILE_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, VECTOR_INDEX_RECONCILE_SCHEDULE_ID, schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_analysis_job_reconciliation_schedule(client: Client) -> None:
    """Create the analysis-job reconciliation schedule.

    Created by default, like its sibling above; what differs is what the sweep
    DOES: it never terminates a workflow, it writes a terminal status on a
    row whose run is demonstrably gone or demonstrably stuck. That write is
    reversible — a run that later recovers reports over it — while NOT running
    the sweep preserves the condition it exists to end, where a stuck analysis
    and a running one are the same picture for days (2026-08-18: 33 rows, the
    oldest six weeks old, each holding a nightly-sweep slot). Kill-switch:
    ``AI_COUNCIL_ANALYSIS_JOB_RECONCILIATION_ENABLED=false`` removes the schedule
    (:func:`remove_switched_off_schedule`). Registered through :func:`ensure_schedule`.
    """
    if not settings.analysis_job_reconciliation_enabled:
        await remove_switched_off_schedule(
            client, ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID,
            "AI_COUNCIL_ANALYSIS_JOB_RECONCILIATION_ENABLED",
        )
        return

    from orchestrator_service.workflows.analysis_job_reconciliation import (
        AnalysisJobReconciliationSweepInput,
    )

    interval = timedelta(
        seconds=settings.analysis_job_reconciliation_interval_seconds,
    )
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            AnalysisJobReconciliationSweepWorkflow.run,
            AnalysisJobReconciliationSweepInput(),
            id=f"{ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, ANALYSIS_JOB_RECONCILIATION_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_project_main_poll_schedule(client: Client) -> None:
    """Auto-create the project main-branch commit-poll sweep (T1.8, ADR-024 §5).

    Drives ``ProjectMainPollSweepWorkflow`` — the HOT half of the two-speed
    pipeline (ADR-027): every fire polls forge-service for main-branch commits
    newer than each project's watermark and triggers a hot re-analysis. Always
    created (not env-gated): the sweep is cheap by construction — the first
    observation of a project only baselines the watermark (no analysis), forge
    failures degrade per-project without advancing watermarks, and an empty
    forge-project roster makes the fire a no-op. Registered through :func:`ensure_schedule`.
    """
    from orchestrator_service.workflows.project_main_poll import (
        ProjectMainPollSweepInput,
        ProjectMainPollSweepWorkflow,
    )

    interval = timedelta(seconds=settings.project_main_poll_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            ProjectMainPollSweepWorkflow.run,
            ProjectMainPollSweepInput(),
            id=f"{PROJECT_MAIN_POLL_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
    )
    await ensure_schedule(
        client, PROJECT_MAIN_POLL_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_knowledge_seed_schedule(client: Client) -> None:
    """Auto-create the knowledge-seed sweep (AM-11.3, audit AF-3).

    This is what gives the history seed a caller. It shipped registered in the worker and
    startable only by hand in Temporal, so a project connected on Monday still had an empty
    knowledge base on Friday.

    Created by default rather than opt-in, for the reason the commit poll gives: the sweep is
    cheap by construction — one state-service query per fire, and a repository with a
    successful run drops out of the eligibility JOIN, so a settled deployment starts no
    children and makes no forge calls at all. Opt-in would mean the feature works when an
    operator remembers a flag rather than when a repository is linked.
    ``AI_COUNCIL_KNOWLEDGE_SEED_ENABLED=false`` removes the schedule
    (:func:`remove_switched_off_schedule`).

    ``SKIP`` on overlap: a fire that is still walking a large history must not have a second
    one started beside it. Registered through :func:`ensure_schedule`.
    """
    if not settings.knowledge_seed_enabled:
        await remove_switched_off_schedule(
            client, KNOWLEDGE_SEED_SCHEDULE_ID, "AI_COUNCIL_KNOWLEDGE_SEED_ENABLED",
        )
        return
    from orchestrator_service.workflows.seed_knowledge_sweep import (
        SeedKnowledgeSweepInput,
        SeedKnowledgeSweepWorkflow,
    )

    interval = timedelta(seconds=settings.knowledge_seed_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            SeedKnowledgeSweepWorkflow.run,
            SeedKnowledgeSweepInput(),
            id=f"{KNOWLEDGE_SEED_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
    )
    await ensure_schedule(
        client, KNOWLEDGE_SEED_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_ticket_source_poll_schedule(client: Client) -> None:
    """Auto-create the ticket-source (Redmine) poll sweep schedule (ADR-056).

    ON by default (``ticket_source_poll_enabled``): with no bindings a fire lists
    no ticket sources and returns, so the feature works the moment a user binds a
    Redmine project. ``AI_COUNCIL_TICKET_SOURCE_POLL_ENABLED=false`` removes the
    schedule (:func:`remove_switched_off_schedule`) — it used to leave an existing
    one firing. Registered through :func:`ensure_schedule`.
    """
    if not settings.ticket_source_poll_enabled:
        await remove_switched_off_schedule(
            client, TICKET_SOURCE_POLL_SCHEDULE_ID, "AI_COUNCIL_TICKET_SOURCE_POLL_ENABLED",
        )
        return
    from orchestrator_service.workflows.ticket_source_poll import (
        TicketSourcePollSweepInput,
        TicketSourcePollSweepWorkflow,
    )

    interval = timedelta(seconds=settings.ticket_source_poll_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            TicketSourcePollSweepWorkflow.run,
            TicketSourcePollSweepInput(),
            id=f"{TICKET_SOURCE_POLL_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
        # BUFFER_ONE, not SKIP (ADR-174): a sweep waits for the distillation of its own batch on
        # the host worker, and during an import that outlasts the interval — measured 2026-09-29,
        # 3 min of sync then 16 min of distillation. SKIP dropped the next fire and the import
        # synced every other interval; BUFFER_ONE starts it the moment the running sweep ends,
        # never two at once and never more than one waiting.
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.BUFFER_ONE),
    )
    await ensure_schedule(
        client, TICKET_SOURCE_POLL_SCHEDULE_ID, schedule, detail=f"every {interval.total_seconds():.0f}s",
    )


NIGHTLY_ANALYSIS_SCHEDULE_ID = "nightly-analysis-sweep"

# Midnight UTC. Temporal ``ScheduleSpec`` cron expressions evaluate in UTC
# unless a ``time_zone_name`` is set, so this fires at 00:00 UTC.
_NIGHTLY_ANALYSIS_CRON = "0 0 * * *"



async def ensure_nightly_analysis_schedule(client: Client) -> None:
    """Auto-create the nightly full-analysis sweep schedule (00:00 UTC).

    Always created (not env-gated): the sweep re-runs the full pipeline over
    every project once a night, at most a few at a time (self-throttling), so it
    is safe to run everywhere. Registered through :func:`ensure_schedule`.
    ``ScheduleOverlapPolicy.SKIP`` guards the case where a sweep runs longer than
    24h: the next fire is skipped rather than stacking a second concurrent sweep.
    """
    from orchestrator_service.workflows.nightly_analysis import (
        NightlyAnalysisSweepInput,
        NightlyAnalysisSweepWorkflow,
    )

    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            NightlyAnalysisSweepWorkflow.run,
            NightlyAnalysisSweepInput(),
            id=f"{NIGHTLY_ANALYSIS_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=[_NIGHTLY_ANALYSIS_CRON]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
    )
    await ensure_schedule(
        client, NIGHTLY_ANALYSIS_SCHEDULE_ID, schedule, detail=f"cron {_NIGHTLY_ANALYSIS_CRON!r}, UTC",
    )



BRANCH_OVERLAY_SWEEP_SCHEDULE_ID = "branch-overlay-sweep"


async def ensure_branch_overlay_sweep_schedule(client: Client) -> None:
    """Auto-create the branch-overlay refresh sweep (audit AF-63).

    Before this, a branch overlay was recomputed only when somebody opened the branches screen
    and pressed a button — so the history and the architecture a branch reader was served were
    as fresh as the last time a human happened to look. Worse after AF-66, which added a way to
    go stale that looking cannot reveal: the BASE moving under a branch that never moved.

    Overlap is SKIPPED rather than queued: the child sweeps are idempotent, and a fire that
    piles up behind a long one would arrive to redo work the previous fire has already taken.

    The work each fire does is bounded in graph-service (activity window + per-project budget),
    not by the interval here, so shortening the interval shortens LATENCY rather than multiplying
    load — which is what makes an hourly default safe on an install with 1 947 branches.
    """
    interval = timedelta(seconds=settings.branch_overlay_sweep_interval_seconds)
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            BranchOverlaySweepWorkflow.run,
            BranchOverlaySweepInput(),
            id=f"{BRANCH_OVERLAY_SWEEP_SCHEDULE_ID}-workflow",
            task_queue=settings.task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
    )
    await ensure_schedule(
        client,
        BRANCH_OVERLAY_SWEEP_SCHEDULE_ID,
        schedule,
        detail=f"every {interval.total_seconds():.0f}s",
    )


async def ensure_open_schedules(client: Client) -> None:
    """Remove the retired schedules, then create or reconcile every schedule of the open orchestrator."""
    await delete_legacy_schedules(client)
    await ensure_close_stale_sessions_schedule(client)
    await ensure_rollup_knowledge_access_schedule(client)
    await ensure_rollup_search_followups_schedule(client)
    await ensure_archive_old_partitions_schedule(client)
    await ensure_dev_server_reconciliation_schedule(client)
    await ensure_task_mr_poll_schedule(client)
    await ensure_project_main_poll_schedule(client)
    await ensure_ticket_source_poll_schedule(client)
    await ensure_knowledge_seed_schedule(client)
    await ensure_task_snapshot_cleanup_schedule(client)
    await ensure_review_material_cleanup_schedule(client)
    await ensure_mr_review_sweep_schedule(client)
    await ensure_task_lifecycle_reconciliation_schedule(client)
    await ensure_analysis_queue_reconciliation_schedule(client)
    await ensure_claim_review_sweep_schedule(client)
    await ensure_knowledge_review_dispatch_schedule(client)
    await ensure_orphan_data_sweep_schedule(client)
    await ensure_vector_index_reconcile_schedule(client)
    await ensure_analysis_job_reconciliation_schedule(client)
    await ensure_nightly_analysis_schedule(client)
    await ensure_branch_overlay_sweep_schedule(client)


async def _run_worker(client: Client, extension: OrchestratorExtension) -> None:
    worker = build_worker(client, extension)
    logger.info("Temporal worker started: queue=%s", settings.task_queue)
    await worker.run()


async def main() -> None:
    """Start Temporal worker, gRPC and HTTP server concurrently."""
    logging.basicConfig(level=logging.INFO)
    setup_tracing(settings)
    # Before any side effect: a paid build whose extension does not import never starts as an open one.
    extension = load_extension("orchestrator_service", OrchestratorExtension)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d, Temporal=%s",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
        settings.temporal_host,
    )

    client = await Client.connect(
        settings.temporal_host,
        namespace=settings.temporal_namespace,
        # The worker built on this client inherits it, so workflows started from a request join
        # that request's trace and their activities follow. Proven under the default sandbox by
        # tests/unit/test_orchestrator/test_a_workflow_joins_the_trace_that_started_it.py.
        interceptors=[TracingInterceptor()],
    )
    set_temporal_client(client)

    await ensure_open_schedules(client)
    await extension.ensure_schedules(client)

    await asyncio.gather(
        _run_worker(client, extension),
        serve_grpc([OrchestratorServiceImpl(client)], port=settings.grpc_port),
        serve_http(),
        # A watchdog for the schedules created just above, and deliberately NOT one of them.
        #
        # Three of those schedules stopped firing on 2026-08-22 and nobody knew until
        # 2026-09-10 — nineteen days, during which the knowledge-access aggregate (the only
        # place that history survives partition retention) was not recomputed. A schedule
        # watching schedules would have gone quiet with them; this is a plain coroutine on
        # this loop, so it keeps reporting while Temporal's scheduler is the broken part.
        watch_schedule_liveness(client),
    )


if __name__ == "__main__":
    asyncio.run(main())
