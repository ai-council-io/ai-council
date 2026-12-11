"""The steps of deleting or clearing a project, and of finding the data of projects already gone (ADR-180).

What these do NOT do, first:

* **They do not decide whether a project may go.** A person asked (the purge workflow's input), or
  a person read the orphan report and clicked (``PurgeOrphanScope``, which re-checks). Nothing here
  deletes on its own judgement.
* **They never delete what someone wrote without keeping it first.** A deletion archives the
  project's knowledge and conventions (the export bundle, ADR-023) before any data goes, and a
  failed archive stops the deletion with nothing touched. An orphan holding authored content is
  reported and kept: without its project there is nothing that can export it.
* **A clear leaves overlays, branches, knowledge and every unmarked node** — it takes only what
  the analysis marked as its own (``ai_council_shared.graph_origin``), and the vectors the analysis
  fills (``ANALYSIS_COLLECTIONS``).
* **The orphan sweep does not look at Qdrant.** Vectors carry no index by project this sweep could
  read cheaply; a deleted project's vectors are removed by its purge, and nothing finds the vectors
  of a project deleted before ADR-180.

Why steps rather than one call: the delete that ran inside one HTTP request stopped at its first
timeout — 45 000 of 123 204 nodes on 2026-09-28 — and then deleted the project row anyway, leaving
78 204 nodes with no owner and reporting 204. Each step here is idempotent (it deletes what is
still there), bounded, and heartbeating, so a failed step is retried or named, and asking again
resumes.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import grpclib
import grpclib.const
from ai_council_proto.ai_council.authz.v1 import AuthzServiceStub, PurgeProjectRolesRequest
from ai_council_proto.ai_council.graph.v1 import (
    DescribeProjectScopeRequest,
    DescribeProjectScopeResponse,
    GraphServiceStub,
    ListProjectScopesRequest,
    PurgeProjectDataBatchRequest,
    PurgeProjectDataBatchResponse,
    PurgeScope,
)
from ai_council_proto.ai_council.rag.v1 import ExportProjectKnowledgeRequest, RagServiceStub
from ai_council_proto.ai_council.state.v1 import (
    ClearProjectPurgeRequest,
    DeleteProjectRequest,
    GetProjectRequest,
    OrphanScope,
    ProjectClearOutcome,
    RecordOrphanSweepRequest,
    SaveProjectArchiveRequest,
    SetProjectPurgeErrorRequest,
    StateServiceStub,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeleteProjectDataRequest as VectorDeleteRequest,
)
from ai_council_proto.ai_council.vector.v1 import VectorServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub, deadline_for_budget
from ai_council_shared.pacing import Paced
from ai_council_shared.staging import ALL_AREAS, StagingArea
from ai_council_shared.vector_collections import ANALYSIS_COLLECTIONS, SEARCHABLE_COLLECTIONS
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError

from orchestrator_service.analysis_request import (
    ACTIVE_JOB_IDS_QUERY,
    analysis_child_workflow_id,
    queue_workflow_id,
)
from orchestrator_service.config import settings
from orchestrator_service.health import get_temporal_client
from orchestrator_service.project_listing import every_project
from orchestrator_service.temporal_errors import is_workflow_not_found
from orchestrator_service.workflow_ids import branch_sync_workflow_id, seed_workflow_id

logger = logging.getLogger(__name__)

#: The purge kinds, as state-service spells them.
PURGE_DELETE = "delete"
PURGE_CLEAR = "clear"

#: Exporting a knowledge base and storing it. The export reads the whole of it from the graph,
#: so its time grows with what people wrote — ai_council holds 2 601 entries and 92 conventions
#: (2026-09-28).
ARCHIVE_BUDGET_S = 900

#: Deleting a project's graph, batch by batch. Sized from ten times the largest project graph
#: measured (`tests/scale_profile.py`: 530 199 nodes with overlays → 5.3 M) at the pace of a
#: batch; a retried attempt continues where the last one stopped, so the budget bounds one
#: attempt rather than the whole purge.
GRAPH_PURGE_BUDGET_S = 3600
#: How long the workflow waits between two heartbeats before calling an attempt lost.
GRAPH_PURGE_HEARTBEAT_S = 120
#: One batch is one short transaction; a batch that has not answered in this long is hung, not
#: slow, and the next attempt asks again rather than waiting out the whole budget.
PURGE_BATCH_CALL_TIMEOUT_S = 300
#: A heartbeat at most this often while batches run.
_BEAT_EVERY_S = 10

#: Deleting a project's points from every collection (or the analysis's collections, for a
#: clear): one filtered delete per collection.
VECTOR_PURGE_BUDGET_S = 600

#: Finding the graph data of projects that no longer exist: one pass over the Entity(project_id)
#: index (6.7 s for 3.29 M nodes on the stand, 2026-09-28), the state listing, and a
#: description of each candidate, bounded by the candidate's own size.
ORPHAN_SWEEP_BUDGET_S = 1800
#: Naming the purges that stopped without a word: one listing of every project, one describe per
#: project whose purge is marked. Declared once — the workflow's start_to_close and the stub's
#: transport deadline both read it.
STALLED_PURGE_BUDGET_S = 300
#: How old a mark must be before its missing run means anything. The mark is written a moment
#: before the run starts; inside this window "no run" is the ordinary state of a purge being born.
STALLED_PURGE_GRACE_S = 900


def project_purge_workflow_id(project_id: str, kind: str) -> str:
    """One run per project and kind: asking for the same purge again attaches to it."""
    return f"project-purge-{kind}-{project_id}"

#: The sweep's verdicts, as `OrphanScope.verdict` spells them.
VERDICT_PURGEABLE = "purgeable"
VERDICT_TOO_RECENT = "too_recent"
VERDICT_HAS_AUTHORED = "has_authored"
VERDICT_UNCONFIRMED = "unconfirmed"


def _resolve_temporal_client() -> Client | None:
    """Seam: the worker's process-wide client (patched in tests)."""
    return get_temporal_client()


# --------------------------------------------------------------------------------------------
# Stop the project's writers
# --------------------------------------------------------------------------------------------


@dataclass
class WritersStopped:
    """What was asked to stop. Asked, not proven: a cancellation is delivered, and the purge's
    later passes take whatever a writer still managed to write."""

    analyses_cancelled: int = 0
    workflows_cancelled: list[str] = field(default_factory=list)


def _project_workflow_ids(project_id: str) -> list[str]:
    """The long-running workflows that write a project's graph, by their deterministic ids."""
    return [
        branch_sync_workflow_id(project_id),
        seed_workflow_id(project_id),
    ]


@activity.defn
async def stop_project_writers(project_id: str) -> WritersStopped:
    """Cancel the project's queued and running analyses and its long-running writers.

    Best-effort by design, and said so: a workflow that is not running is nothing to stop, and
    one that does not answer is left — the deletion then takes what it wrote on its second graph
    pass, and a clear leaves analysis output that the next clear takes.
    """
    client = _resolve_temporal_client()
    if client is None:
        raise RuntimeError("Temporal client unavailable — cannot stop the project's writers")
    stopped = WritersStopped()

    queue = client.get_workflow_handle(queue_workflow_id(project_id))
    try:
        jobs = list(await queue.query(ACTIVE_JOB_IDS_QUERY, result_type=list[str]))
    except Exception as exc:  # noqa: BLE001 — a queue that is not there holds nothing
        if not is_workflow_not_found(exc):
            logger.warning(
                "Analysis queue of project %s did not answer; its jobs are not cancelled",
                project_id, exc_info=True,
            )
        jobs = []
    for job_id in jobs:
        try:
            await queue.signal("cancel_request", job_id)
        except Exception:  # noqa: BLE001 — per-job isolation
            logger.warning("Could not withdraw job %s from the queue", job_id, exc_info=True)
        try:
            await client.get_workflow_handle(
                analysis_child_workflow_id(project_id, job_id),
            ).cancel()
        except Exception as exc:  # noqa: BLE001 — a job still queued has no run to cancel
            if not is_workflow_not_found(exc):
                logger.warning("Could not cancel analysis %s", job_id, exc_info=True)
        stopped.analyses_cancelled += 1

    for workflow_id in _project_workflow_ids(project_id):
        try:
            await client.get_workflow_handle(workflow_id).cancel()
        except Exception as exc:  # noqa: BLE001 — not running is the common case
            if not is_workflow_not_found(exc):
                logger.warning("Could not cancel %s", workflow_id, exc_info=True)
            continue
        stopped.workflows_cancelled.append(workflow_id)
    logger.info(
        "Stopped the writers of project %s: analyses=%d workflows=%s",
        project_id, stopped.analyses_cancelled, stopped.workflows_cancelled,
    )
    return stopped


# --------------------------------------------------------------------------------------------
# Archive what people wrote
# --------------------------------------------------------------------------------------------


@dataclass
class ArchiveRequest:
    project_id: str
    requested_by: str = ""


@dataclass
class ArchiveResult:
    archive_id: str = ""
    knowledge_entries: int = 0
    conventions: int = 0
    bundle_bytes: int = 0


@activity.defn
async def archive_project_knowledge(request: ArchiveRequest) -> ArchiveResult:
    """Export the project's knowledge and conventions — everyone's drafts included — and store it.

    The bundle never crosses Temporal (a knowledge base runs to megabytes, a payload stops at
    two); it goes from rag-service to state-service inside this one attempt. A failure raises,
    and the deletion stops before anything is deleted.
    """
    deadline = deadline_for_budget(ARCHIVE_BUDGET_S)
    state, state_channel = create_stub(StateServiceStub, settings.state_service_host, timeout=deadline)
    rag, rag_channel = create_stub(RagServiceStub, settings.rag_service_host, timeout=deadline)
    try:
        project = (await state.get_project(GetProjectRequest(id=request.project_id))).project
        export = await rag.export_project_knowledge(ExportProjectKnowledgeRequest(
            project_id=request.project_id,
            caller_user_id=request.requested_by,
            include_all_drafts=True,
        ))
        info = await state.save_project_archive(SaveProjectArchiveRequest(
            project_id=request.project_id,
            project_name=project.name,
            company_id=project.company_id,
            archived_by=request.requested_by,
            reason="delete",
            bundle=export.bundle,
            knowledge_entries=export.knowledge_entry_count,
            conventions=export.convention_count,
        ))
    finally:
        await close_channel_safely(rag_channel)
        await close_channel_safely(state_channel)
    logger.info(
        "Archived project %s before deletion: archive=%s entries=%d conventions=%d bytes=%d",
        request.project_id, info.id, info.knowledge_entries, info.conventions, info.bundle_bytes,
    )
    return ArchiveResult(
        archive_id=info.id,
        knowledge_entries=info.knowledge_entries,
        conventions=info.conventions,
        bundle_bytes=info.bundle_bytes,
    )


# --------------------------------------------------------------------------------------------
# Graph and vectors
# --------------------------------------------------------------------------------------------


@dataclass
class GraphPurgeRequest:
    project_id: str
    #: "all" (a deletion, an orphan) | "analysis" (a clear).
    scope: Literal["all", "analysis"]


@dataclass
class GraphPurgeResult:
    deleted: int = 0
    batches: int = 0
    #: A clear only: what stayed in the base scope, and how much of it is someone's work.
    kept: int = 0
    kept_authored: int = 0
    #: Relationships graph-service removed before their nodes (it takes a phase's edges first).
    edges_deleted: int = 0

    @classmethod
    def resumed(cls, details: Sequence[Any]) -> GraphPurgeResult:
        """The counts an earlier attempt beat — nodes, then relationships. An attempt of the
        code before edge phases beat the node count alone."""
        return cls(
            deleted=int(details[0]) if details else 0,
            edges_deleted=int(details[1]) if len(details) > 1 else 0,
        )

    def take(self, batch: PurgeProjectDataBatchResponse) -> bool:
        """Count one batch; whether it removed anything — nodes or relationships."""
        self.deleted += batch.deleted_count
        self.edges_deleted += batch.edges_deleted_count
        self.batches += 1
        return bool(batch.deleted_count or batch.edges_deleted_count)


_GRAPH_SCOPES = {"all": PurgeScope.ALL, "analysis": PurgeScope.ANALYSIS}


@activity.defn
async def purge_project_graph(request: GraphPurgeRequest) -> GraphPurgeResult:
    """Call graph-service's bounded batches until it says the scope is empty.

    The running counts — nodes, then relationships — travel in the heartbeat, so a retried
    attempt reports the whole purge, not only its own part — and resumes, because every batch
    deletes what is still there.
    """
    scope = _GRAPH_SCOPES.get(request.scope)
    if scope is None:
        msg = f"a graph purge is 'all' or 'analysis', not {request.scope!r}"
        raise ValueError(msg)
    result = GraphPurgeResult.resumed(activity.info().heartbeat_details)
    beat = Paced(activity.heartbeat, every=_BEAT_EVERY_S)
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(PURGE_BATCH_CALL_TIMEOUT_S),
    )
    idle = 0
    try:
        while True:
            batch = await graph.purge_project_data_batch(PurgeProjectDataBatchRequest(
                project_id=request.project_id, scope=scope,
            ))
            moved = result.take(batch)
            beat(result.deleted, result.edges_deleted)
            if batch.done:
                result.kept = batch.kept_count
                result.kept_authored = batch.kept_authored_count
                break
            idle = 0 if moved else idle + 1
            _refuse_a_stalled_purge(batch.phase, idle)
    finally:
        await close_channel_safely(channel)
    logger.info(
        "Graph purge of project %s (scope=%s): deleted=%d edges_deleted=%d batches=%d kept=%d "
        "kept_authored=%d",
        request.project_id, request.scope, result.deleted, result.edges_deleted, result.batches,
        result.kept, result.kept_authored,
    )
    return result


#: Calls in a row that deleted nothing without finishing. One is the labelling of stragglers
#: (the next call deletes them); a run of them means something keeps writing unlabelled nodes
#: faster than they are labelled, and the loop would never end.
_MAX_IDLE_BATCHES = 20


def _refuse_a_stalled_purge(phase: str, idle: int) -> None:
    """Raise instead of looping forever on answers that cannot end the purge.

    graph-service answers "deleted nothing, not done" only after LABELLING stragglers; any
    other phase with that answer is a broken contract, and even labelling cannot repeat for
    ever. Either way the step fails with a sentence — the purge is not left spinning.
    """
    if not idle:
        return
    if phase != "unlabelled":
        msg = (
            f"graph-service answered a purge batch that deleted nothing and did not finish "
            f"(phase {phase!r}) — the purge cannot make progress"
        )
        raise RuntimeError(msg)
    if idle >= _MAX_IDLE_BATCHES:
        msg = (
            f"{idle} purge batches in a row only labelled nodes outside the index; something is "
            "writing unlabelled nodes faster than the purge takes them"
        )
        raise RuntimeError(msg)


@dataclass
class VectorPurgeRequest:
    project_id: str
    #: A clear empties only the collections the analysis fills; a deletion empties all of them.
    analysis_only: bool = False


@activity.defn
async def purge_project_vectors(request: VectorPurgeRequest) -> int:
    """Delete the project's points; the number of points deleted.

    Overlays carry no points (0 of 377 k on the stand, 2026-09-28), so the base id is all of it.
    """
    collections = ANALYSIS_COLLECTIONS if request.analysis_only else SEARCHABLE_COLLECTIONS
    vector, channel = create_stub(
        VectorServiceStub, settings.vector_service_host,
        timeout=deadline_for_budget(VECTOR_PURGE_BUDGET_S),
    )
    try:
        resp = await vector.delete_project_data(VectorDeleteRequest(
            project_id=request.project_id, collection_names=list(collections),
        ))
    finally:
        await close_channel_safely(channel)
    logger.info(
        "Vector purge of project %s: %d point(s) from %s",
        request.project_id, resp.deleted_count, list(collections),
    )
    return resp.deleted_count


# --------------------------------------------------------------------------------------------
# Files, roles, the row
# --------------------------------------------------------------------------------------------


@dataclass
class DiskRemoval:
    removed: list[str] = field(default_factory=list)
    #: Paths left alone because they resolved outside the clones volume.
    refused: list[str] = field(default_factory=list)


def _remove_path(target: Path, volume: Path) -> str:
    """Remove one of the project's paths; "absent", "unlinked", "removed" or "refused".

    A symlink is UNLINKED and never followed: a local project's repository under its clone root
    is a link to the developer's own working tree (`/projects/<name>`), and following it would
    delete their code. ``shutil.rmtree`` does not follow the links inside a tree either — it
    unlinks them — and refuses to start on a link, which is why the top is checked first.
    """
    if not target.is_symlink() and not target.exists():
        return "absent"
    if target.is_symlink():
        target.unlink()
        return "unlinked"
    try:
        target.resolve().relative_to(volume.resolve())
    except ValueError:
        return "refused"
    shutil.rmtree(target)
    return "removed"


@activity.defn
async def remove_project_disk(project_id: str) -> DiskRemoval:
    """Remove the project's clone root and its directory in every staging area.

    The staging areas are read off ``ai_council_shared.staging.ALL_AREAS`` rather than listed
    here: an area keyed by project holds ``<area>/<project_id>``, and one keyed by task, run or
    rule identity never holds a directory named by a project id — so trying every area removes
    exactly this project's material, including an area added after this was written.
    """
    uuid.UUID(project_id)  # a project id is a uuid; anything else could climb out of the volume
    volume = Path(settings.clones_dir)
    targets = [volume / project_id, *(StagingArea(volume, area).path(project_id) for area in ALL_AREAS)]
    beat = Paced(activity.heartbeat, every=_BEAT_EVERY_S)
    removal = DiskRemoval()
    for target in targets:
        beat(str(target))
        outcome = await asyncio.to_thread(_remove_path, target, volume)
        if outcome in ("removed", "unlinked"):
            removal.removed.append(str(target))
        elif outcome == "refused":
            removal.refused.append(str(target))
            logger.warning("Left %s alone: it resolves outside %s", target, volume)
    logger.info("Removed the files of project %s: %s", project_id, removal.removed)
    return removal


@dataclass
class RolesPurgeRequest:
    project_id: str
    company_id: str
    requested_by: str = ""


@activity.defn
async def purge_project_roles(request: RolesPurgeRequest) -> int:
    """Drop the deleted project's roles in its company; the number dropped."""
    if not request.company_id:
        return 0  # a project in no company has no company roles to drop
    authz, channel = create_stub(AuthzServiceStub, settings.authz_service_host)
    try:
        resp = await authz.purge_project_roles(PurgeProjectRolesRequest(
            company_id=request.company_id,
            project_id=request.project_id,
            actor_user_id=request.requested_by,
        ))
    finally:
        await close_channel_safely(channel)
    return resp.removed_count


@activity.defn
async def delete_project_row(project_id: str) -> bool:
    """Delete the project's row — the last step of a deletion. False: it was already gone."""
    state, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await state.delete_project(DeleteProjectRequest(id=project_id))
    except grpclib.GRPCError as exc:
        if exc.status == grpclib.const.Status.NOT_FOUND:
            return False
        raise
    finally:
        await close_channel_safely(channel)
    return True


@dataclass
class ClearFinish:
    """What a finished clear measured, for the person who asked (``ProjectClearOutcome``)."""

    project_id: str
    requested_by: str = ""
    nodes_deleted: int = 0
    nodes_kept: int = 0
    nodes_kept_authored: int = 0
    points_deleted: int = 0


@activity.defn
async def finish_project_clear(finish: ClearFinish) -> None:
    """A clear finished: the project stops showing "Clearing…" and shows what the clear did.

    Every count is passed explicitly, so a clear that found nothing reaches state-service as a
    measured zero — an outcome left unset would be refused there as unmeasured.
    """
    state, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await state.clear_project_purge(ClearProjectPurgeRequest(
            project_id=finish.project_id,
            outcome=ProjectClearOutcome(
                requested_by=finish.requested_by,
                nodes_deleted=finish.nodes_deleted,
                nodes_kept=finish.nodes_kept,
                nodes_kept_authored=finish.nodes_kept_authored,
                points_deleted=finish.points_deleted,
            ),
        ))
    finally:
        await close_channel_safely(channel)


@dataclass
class PurgeFailure:
    project_id: str
    #: The sentence a person reads on the project: the step, and why it ran out.
    error: str


@activity.defn
async def record_purge_failure(failure: PurgeFailure) -> None:
    """Write the failed step on the project, where a person reads it and asks again."""
    state, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await state.set_project_purge_error(SetProjectPurgeErrorRequest(
            project_id=failure.project_id, error=failure.error,
        ))
    except grpclib.GRPCError as exc:
        if exc.status != grpclib.const.Status.NOT_FOUND:
            raise
        # The row went first (a deletion that failed after its last step) — nothing to show on.
        logger.warning(
            "Purge of project %s failed after its row was gone: %s", failure.project_id,
            failure.error,
        )
    finally:
        await close_channel_safely(channel)


@dataclass
class StalledPurges:
    #: Marked purges old enough to judge.
    checked: int = 0
    #: Those whose run was gone: each now carries the reason on its project.
    named: list[str] = field(default_factory=list)
    #: Those whose run Temporal could not be asked about — left as they were.
    unknown: list[str] = field(default_factory=list)


@activity.defn
async def name_stalled_purges() -> StalledPurges:
    """Write a reason on every purge whose run is gone without one (ADR-180).

    A run records its own failure when a STEP runs out. It cannot when it never started, failed
    outside a step (a nondeterminism fail-fast, a workflow task error) or was terminated — and
    then the project reads "deleting" forever: no run works on it, no reason is shown, and the
    screen offers nothing to press. Written here, the reason turns it into a stopped purge the
    person can ask for again, which starts a new run that resumes.

    What this does not do: judge a mark younger than ``STALLED_PURGE_GRACE_S`` (its run may be
    starting), or a run Temporal could not be asked about — not knowing is not evidence that it
    died. A purge that already carries a reason is left as it is.
    """
    client = _resolve_temporal_client()
    if client is None:
        raise RuntimeError("Temporal client unavailable — cannot tell a stalled purge from a running one")
    result = StalledPurges()
    now = int(datetime.now(UTC).timestamp())
    state, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(STALLED_PURGE_BUDGET_S),
    )
    try:
        for project in await every_project(state, include_deleting=True):
            purge = project.purge
            if not purge.kind or purge.error:
                continue
            if purge.requested_at and now - purge.requested_at < STALLED_PURGE_GRACE_S:
                continue
            result.checked += 1
            workflow_id = project_purge_workflow_id(project.id, purge.kind)
            try:
                described = await client.get_workflow_handle(workflow_id).describe()
                status = described.status
            except RPCError as exc:
                if not is_workflow_not_found(exc):
                    logger.warning(
                        "Could not ask Temporal about purge %s; left as it is", workflow_id,
                        exc_info=True,
                    )
                    result.unknown.append(project.id)
                    continue
                status = None
            if status == WorkflowExecutionStatus.RUNNING:
                continue
            what = "deletion" if purge.kind == PURGE_DELETE else "clear"
            how = "never started" if status is None else f"ended {status.name.lower()}"
            await state.set_project_purge_error(SetProjectPurgeErrorRequest(
                project_id=project.id,
                error=(
                    f"The {what} stopped without finishing: its run {how}. Asking again "
                    "resumes it."
                ),
            ))
            result.named.append(project.id)
            logger.warning("Named a stalled %s of project %s: run %s", what, project.id, how)
    finally:
        await close_channel_safely(channel)
    return result


# --------------------------------------------------------------------------------------------
# Orphan data: graph scopes whose project is gone
# --------------------------------------------------------------------------------------------


def judge_orphan(
    described: DescribeProjectScopeResponse,
    *,
    now: datetime,
    quiet_seconds: int,
) -> tuple[str, str]:
    """(verdict, reason) for a scope whose project state-service confirmed gone.

    Authored content wins over age: without its project, nothing can export it (the export
    reads the project row), so it is kept whatever its age — a person decides. Age is proven
    only by a timestamp; a scope whose nodes carry none is not provably quiet.
    """
    if described.authored_nodes:
        return VERDICT_HAS_AUTHORED, (
            f"holds {described.authored_nodes} authored node(s) — knowledge, conventions or "
            "review results; nothing can archive them without the project, so they are kept"
        )
    if not described.last_write:
        return VERDICT_TOO_RECENT, (
            "no node carries a write time, so how long the data has been quiet cannot be shown"
        )
    try:
        written = datetime.fromisoformat(described.last_write).replace(tzinfo=UTC)
    except ValueError:
        return VERDICT_TOO_RECENT, (
            f"its last write time {described.last_write!r} cannot be read, so how long the data "
            "has been quiet cannot be shown"
        )
    quiet = (now - written).total_seconds()
    days = quiet_seconds // 86_400
    if quiet < quiet_seconds:
        return VERDICT_TOO_RECENT, (
            f"last written {described.last_write} — inside the {days}-day quiet window, "
            "so it may still be somebody's live work"
        )
    return VERDICT_PURGEABLE, (
        f"its project is gone, nothing written since {described.last_write} "
        f"({int(quiet // 86_400)} days), and nothing in it was written by a person"
    )


async def _every_project_id(state: StateServiceStub) -> set[str]:
    """Every project id — a project in deletion is not an orphan: its purge owns its data."""
    return {p.id for p in await every_project(state, include_deleting=True)}




async def _gone(state: StateServiceStub, project_id: str) -> bool | None:
    """True: NOT_FOUND. False: the row exists. None: state-service did not answer — unknown."""
    try:
        await state.get_project(GetProjectRequest(id=project_id))
    except grpclib.GRPCError as exc:
        if exc.status == grpclib.const.Status.NOT_FOUND:
            return True
        logger.warning("Could not confirm project %s is gone", project_id, exc_info=True)
        return None
    except Exception:  # noqa: BLE001 — transport failure is "unknown", never "gone"
        logger.warning("Could not confirm project %s is gone", project_id, exc_info=True)
        return None
    return False


async def _record_failed_sweep(
    state: StateServiceStub,
    result: OrphanSweepResult,
    orphans: list[OrphanScope],
    exc: BaseException,
) -> None:
    try:
        await state.record_orphan_sweep(RecordOrphanSweepRequest(
            interval_seconds=settings.orphan_data_sweep_interval_seconds,
            failure=f"{type(exc).__name__}: {exc}"[:2000],
            scopes_seen=result.scopes_seen,
            live_projects=result.live_projects,
            orphans=orphans,
        ))
    except Exception:  # noqa: BLE001 — the sweep's own failure is what gets raised
        logger.warning("Could not record the failed orphan sweep", exc_info=True)


@dataclass
class OrphanSweepResult:
    scopes_seen: int = 0
    live_projects: int = 0
    orphans: int = 0
    purgeable: int = 0


@activity.defn
async def sweep_orphan_data() -> OrphanSweepResult:
    """Report the graph scopes whose project is gone, with a verdict each; delete nothing.

    A candidate is a project id holding nodes with no project row in any listing page; it is
    reported only once state-service answers NOT_FOUND for it by id (ADR-164's rule: absence is
    proven, never inferred from a listing). The report replaces the last one in state-service,
    where System Health reads it.
    """
    deadline = deadline_for_budget(ORPHAN_SWEEP_BUDGET_S)
    graph, graph_channel = create_stub(GraphServiceStub, settings.graph_service_host, timeout=deadline)
    state, state_channel = create_stub(StateServiceStub, settings.state_service_host, timeout=deadline)
    beat = Paced(activity.heartbeat, every=_BEAT_EVERY_S)
    now = datetime.now(UTC)
    result = OrphanSweepResult()
    orphans: list[OrphanScope] = []
    try:
        beat("listing the graph's project scopes")
        scopes = (await graph.list_project_scopes(ListProjectScopesRequest())).scopes
        activity.heartbeat("listing the projects")
        live = await _every_project_id(state)
        result.scopes_seen, result.live_projects = len(scopes), len(live)
        for scope in scopes:
            if scope.project_id in live:
                continue
            beat(scope.project_id)
            gone = await _gone(state, scope.project_id)
            if gone is False:
                continue  # created after the listing was read
            described = await graph.describe_project_scope(
                DescribeProjectScopeRequest(project_id=scope.project_id),
            )
            if gone is None:
                verdict, reason = VERDICT_UNCONFIRMED, (
                    "state-service did not confirm the project is gone; nothing is judged on a guess"
                )
            else:
                verdict, reason = judge_orphan(
                    described, now=now, quiet_seconds=settings.orphan_data_quiet_seconds,
                )
            orphans.append(OrphanScope(
                project_id=scope.project_id,
                nodes=described.nodes,
                overlay_nodes=described.overlay_nodes,
                analysis_nodes=described.analysis_nodes,
                authored_nodes=described.authored_nodes,
                last_write=described.last_write,
                nodes_by_kind=dict(described.nodes_by_kind),
                verdict=verdict,
                reason=reason,
            ))
        await state.record_orphan_sweep(RecordOrphanSweepRequest(
            interval_seconds=settings.orphan_data_sweep_interval_seconds,
            scopes_seen=result.scopes_seen,
            live_projects=result.live_projects,
            orphans=orphans,
        ))
    except Exception as exc:
        # The report says the look failed, and why, rather than going on showing the last one
        # as if it were current. What was judged before the failure stays in it.
        await _record_failed_sweep(state, result, orphans, exc)
        raise
    finally:
        await close_channel_safely(state_channel)
        await close_channel_safely(graph_channel)
    result.orphans = len(orphans)
    result.purgeable = sum(1 for o in orphans if o.verdict == VERDICT_PURGEABLE)
    logger.info(
        "Orphan data sweep: scopes=%d live=%d orphans=%d purgeable=%d",
        result.scopes_seen, result.live_projects, result.orphans, result.purgeable,
    )
    return result
