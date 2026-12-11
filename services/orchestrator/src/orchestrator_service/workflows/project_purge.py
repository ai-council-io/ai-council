"""Deleting or clearing a project, purging an orphan, and the sweep that finds orphans (ADR-180).

``ProjectPurgeWorkflow`` — the one road for "Delete project" and "Clear analysis data":

    stop the project's writers
    delete: archive its knowledge and conventions — a failure here stops everything, nothing touched
    purge its graph in bounded batches (a clear: only what the analysis marked)
    purge its vectors (a clear: only the analysis's collections)
    delete: remove its files, drop its roles, purge the graph once more (late writes), delete its row
    clear:  drop the "Clearing…" marker

A step that runs out is written on the project (``record_purge_failure``) as a sentence a person
reads, and the run ends. Asking again starts a new run that resumes: every step deletes what is
still there. The row goes LAST, so a failed deletion leaves a project a person can see, read the
failure on, and retry — the gateway used to delete the row after a failed graph purge and answer
204, which is how 78 204 nodes were left with no owner on 2026-09-28.

``OrphanPurgeWorkflow`` — the purge a person clicks on the orphan report; the servicer re-checked
every condition before starting it. ``OrphanDataSweepWorkflow`` — the scheduled report; it deletes
nothing.

Nondeterminism: all three FAIL FAST (ADR-047 rule 4). Every step is idempotent and holds no
durable state, so a failed run costs nothing that asking again does not restore — while a zombie
retrying a mismatched task forever would leave a project "Deleting…" with no way to say so. The
sweep runs under a fixed schedule id, where a zombie would block every later fire.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.project_purge import (
        ARCHIVE_BUDGET_S,
        GRAPH_PURGE_BUDGET_S,
        GRAPH_PURGE_HEARTBEAT_S,
        ORPHAN_SWEEP_BUDGET_S,
        PURGE_DELETE,
        STALLED_PURGE_BUDGET_S,
        VECTOR_PURGE_BUDGET_S,
        ArchiveRequest,
        ArchiveResult,
        ClearFinish,
        DiskRemoval,
        GraphPurgeRequest,
        GraphPurgeResult,
        OrphanSweepResult,
        PurgeFailure,
        RolesPurgeRequest,
        StalledPurges,
        VectorPurgeRequest,
        archive_project_knowledge,
        delete_project_row,
        finish_project_clear,
        name_stalled_purges,
        purge_project_graph,
        purge_project_roles,
        purge_project_vectors,
        record_purge_failure,
        remove_project_disk,
        stop_project_writers,
        sweep_orphan_data,
    )
    from orchestrator_service.failure_messages import human_reason

ORPHAN_DATA_SWEEP_SCHEDULE_ID = "orphan-data-sweep"


def orphan_purge_workflow_id(project_id: str) -> str:
    return f"orphan-purge-{project_id}"


#: Short steps: a Temporal client call, a single row, a single authz call.
_SHORT = timedelta(seconds=60)
_STOP_WRITERS = timedelta(seconds=120)
#: rmtree of a clone root: files, not RPCs — a large clone with its history is minutes.
_REMOVE_DISK = timedelta(minutes=30)

_RETRY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(seconds=60),
)
#: A graph purge resumes on every attempt, so more attempts cost nothing but time.
_GRAPH_RETRY = RetryPolicy(
    maximum_attempts=5,
    initial_interval=timedelta(seconds=10),
    maximum_interval=timedelta(minutes=2),
)


@dataclass
class ProjectPurgeInput:
    project_id: str
    #: "delete" | "clear".
    kind: str
    requested_by: str = ""
    #: The project's company, read when the purge was asked for — its roles live there.
    company_id: str = ""


@dataclass
class ProjectPurgeOutcome:
    ok: bool = False
    #: The step that ran out, and why — the sentence written on the project. Empty when ok.
    error: str = ""
    archive_id: str = ""
    nodes_deleted: int = 0
    nodes_kept: int = 0
    nodes_kept_authored: int = 0
    points_deleted: int = 0
    files_removed: list[str] = field(default_factory=list)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ProjectPurgeWorkflow:
    """Delete or clear one project, step by step; the row goes last."""

    @workflow.run
    async def run(self, inp: ProjectPurgeInput) -> ProjectPurgeOutcome:
        deleting = inp.kind == PURGE_DELETE
        outcome = ProjectPurgeOutcome()
        step = "stopping the project's analyses"
        try:
            await workflow.execute_activity(
                stop_project_writers, inp.project_id,
                start_to_close_timeout=_STOP_WRITERS, retry_policy=_RETRY,
            )
            if deleting:
                step = "archiving the project's knowledge and conventions (nothing was deleted)"
                archive: ArchiveResult = await workflow.execute_activity(
                    archive_project_knowledge,
                    ArchiveRequest(project_id=inp.project_id, requested_by=inp.requested_by),
                    start_to_close_timeout=timedelta(seconds=ARCHIVE_BUDGET_S),
                    retry_policy=_RETRY,
                )
                outcome.archive_id = archive.archive_id

            step = "deleting the project's graph data"
            graph = await self._purge_graph(inp.project_id, "all" if deleting else "analysis")
            outcome.nodes_deleted = graph.deleted
            outcome.nodes_kept, outcome.nodes_kept_authored = graph.kept, graph.kept_authored

            step = "deleting the project's vectors"
            outcome.points_deleted = await workflow.execute_activity(
                purge_project_vectors,
                VectorPurgeRequest(project_id=inp.project_id, analysis_only=not deleting),
                start_to_close_timeout=timedelta(seconds=VECTOR_PURGE_BUDGET_S),
                retry_policy=_RETRY,
            )

            if deleting:
                step = "removing the project's files"
                disk: DiskRemoval = await workflow.execute_activity(
                    remove_project_disk, inp.project_id,
                    start_to_close_timeout=_REMOVE_DISK, retry_policy=_RETRY,
                )
                outcome.files_removed = disk.removed
                step = "dropping the project's roles"
                await workflow.execute_activity(
                    purge_project_roles,
                    RolesPurgeRequest(
                        project_id=inp.project_id, company_id=inp.company_id,
                        requested_by=inp.requested_by,
                    ),
                    start_to_close_timeout=_SHORT, retry_policy=_RETRY,
                )
                step = "deleting what was written while the project was being deleted"
                late = await self._purge_graph(inp.project_id, "all")
                outcome.nodes_deleted += late.deleted
                step = "deleting the project's record"
                await workflow.execute_activity(
                    delete_project_row, inp.project_id,
                    start_to_close_timeout=_SHORT, retry_policy=_RETRY,
                )
            else:
                step = "finishing the clear"
                await workflow.execute_activity(
                    finish_project_clear,
                    ClearFinish(
                        project_id=inp.project_id,
                        requested_by=inp.requested_by,
                        nodes_deleted=outcome.nodes_deleted,
                        nodes_kept=outcome.nodes_kept,
                        nodes_kept_authored=outcome.nodes_kept_authored,
                        points_deleted=outcome.points_deleted,
                    ),
                    start_to_close_timeout=_SHORT, retry_policy=_RETRY,
                )
        except ActivityError as exc:
            outcome.error = f"{step[0].upper()}{step[1:]} did not finish: {human_reason(exc)}"
            workflow.logger.warning(
                "Purge (%s) of project %s stopped: %s", inp.kind, inp.project_id, outcome.error,
            )
            await workflow.execute_activity(
                record_purge_failure,
                PurgeFailure(project_id=inp.project_id, error=outcome.error),
                start_to_close_timeout=_SHORT, retry_policy=_RETRY,
            )
            return outcome
        outcome.ok = True
        workflow.logger.info(
            "Purge (%s) of project %s finished: nodes=%d kept=%d points=%d archive=%s",
            inp.kind, inp.project_id, outcome.nodes_deleted, outcome.nodes_kept,
            outcome.points_deleted, outcome.archive_id or "-",
        )
        return outcome

    async def _purge_graph(
        self, project_id: str, scope: Literal["all", "analysis"],
    ) -> GraphPurgeResult:
        return await workflow.execute_activity(
            purge_project_graph,
            GraphPurgeRequest(project_id=project_id, scope=scope),
            start_to_close_timeout=timedelta(seconds=GRAPH_PURGE_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=GRAPH_PURGE_HEARTBEAT_S),
            retry_policy=_GRAPH_RETRY,
        )


@dataclass
class OrphanPurgeInput:
    project_id: str
    confirmed_by: str = ""


@dataclass
class OrphanPurgeOutcome:
    nodes_deleted: int = 0
    points_deleted: int = 0


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class OrphanPurgeWorkflow:
    """Purge the graph and vectors of a project already gone, then refresh the orphan report.

    Nothing is archived here: the servicer refuses a scope holding authored content, because
    without its project nothing can export it (ADR-180).
    """

    @workflow.run
    async def run(self, inp: OrphanPurgeInput) -> OrphanPurgeOutcome:
        graph: GraphPurgeResult = await workflow.execute_activity(
            purge_project_graph,
            GraphPurgeRequest(project_id=inp.project_id, scope="all"),
            start_to_close_timeout=timedelta(seconds=GRAPH_PURGE_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=GRAPH_PURGE_HEARTBEAT_S),
            retry_policy=_GRAPH_RETRY,
        )
        points = await workflow.execute_activity(
            purge_project_vectors,
            VectorPurgeRequest(project_id=inp.project_id),
            start_to_close_timeout=timedelta(seconds=VECTOR_PURGE_BUDGET_S),
            retry_policy=_RETRY,
        )
        # The report a person reads next must not go on listing what was just purged.
        await workflow.execute_activity(
            sweep_orphan_data,
            start_to_close_timeout=timedelta(seconds=ORPHAN_SWEEP_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=GRAPH_PURGE_HEARTBEAT_S),
            retry_policy=_RETRY,
        )
        workflow.logger.info(
            "Orphan purge of %s by %s: nodes=%d points=%d",
            inp.project_id, inp.confirmed_by or "-", graph.deleted, points,
        )
        return OrphanPurgeOutcome(nodes_deleted=graph.deleted, points_deleted=points)


@dataclass
class OrphanDataSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class OrphanDataSweepWorkflow:
    """The scheduled look at project data: what deleted projects left behind, and purges whose
    run is gone without a word. Deletes nothing — it reports, and it writes reasons."""

    @workflow.run
    async def run(self, inp: OrphanDataSweepInput) -> OrphanSweepResult:
        _ = inp
        report: OrphanSweepResult = await workflow.execute_activity(
            sweep_orphan_data,
            start_to_close_timeout=timedelta(seconds=ORPHAN_SWEEP_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=GRAPH_PURGE_HEARTBEAT_S),
            retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=30)),
        )
        stalled: StalledPurges = await workflow.execute_activity(
            name_stalled_purges,
            start_to_close_timeout=timedelta(seconds=STALLED_PURGE_BUDGET_S),
            retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=30)),
        )
        if stalled.named:
            workflow.logger.warning("Named %d stalled purge(s): %s", len(stalled.named), stalled.named)
        return report
