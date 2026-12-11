"""Task-local analysis activities — snapshot fetch + scratch cleanup (T11.5.c.2).

These run on the orchestrator queue (they need the agent-gateway client + the
shared ``/clones`` volume, both of which live with the orchestrator). The heavy
L1-L10 run is a separate activity on the analysis-worker queue
(``run_task_snapshot_analysis``); the two are stitched together by
``TaskAnalysisWorkflow``.

**Claim-check, not a payload**: a work-tree snapshot is multi-MB (this repo's
source is ~3.3 MB compressed; the agent caps at 50 MB), well over Temporal's
~2 MB payload limit. So ``fetch_work_tree_snapshot`` writes the tarball to the
shared ``/clones`` volume and returns a *path*; the analyze activity (which
mounts ``/clones`` read-only) reads it. The bytes never cross the Temporal
boundary. ``cleanup_task_snapshot`` removes the file afterwards (the orchestrator
has RW on the volume; the analysis worker does not).
"""

from __future__ import annotations

import io
import json
import logging
import tarfile
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import betterproto
from ai_council_proto.ai_council.agent.v1 import (
    GetWorkTreeSnapshotRequest,
    RpcRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    StateServiceStub,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskDiffRequest,
    StoreTaskAnalysisReportRequest,
    TaskWorkspaceServiceStub,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.staging import TASK_SNAPSHOT_AREA, StagingArea
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.activities.dispatch_agent import (
    dispatch_to_agent,
    parse_rpc_response,
)
from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

# Non-retryable ApplicationError type — a malformed agent reply or a bad path is
# a protocol/programming break, not transient, so Temporal must stop fast.
TASK_ANALYSIS_INVALID_ARG_ERROR_TYPE = "TaskAnalysisInvalidArgument"

#: How long the VM agent may take to tar a task's work tree and hand it back, in seconds.
#: Sent to agent-gateway as the dispatch's own ``timeout_seconds``, and the workflow's
#: ``start_to_close`` is built from it. The dispatch used to go out with none, so the gateway
#: applied its 60 s default to a job Temporal allowed five minutes.
WORK_TREE_SNAPSHOT_BUDGET_S = 5 * 60

#: How long reading the task's diff from task-workspace-service may take, in seconds.
TASK_CHANGED_PATHS_BUDGET_S = 2 * 60

#: How long handing the report to task-workspace-service for the delta may take, in seconds.
PERSIST_TASK_ANALYSIS_BUDGET_S = 2 * 60

# Subdirectory under ``clones_dir`` that holds ephemeral snapshot tarballs.
def _snapshot_area() -> StagingArea:
    """The staging area task snapshots live in, with its containment.

    Read at call time, not at import: settings are patched in tests, and a
    module-level area would freeze the volume path of whichever import won.
    """
    return StagingArea(settings.clones_dir, TASK_SNAPSHOT_AREA)


def _new_request_id() -> str:
    """Mint a fresh RpcRequest correlation id (monkeypatchable via uuid.uuid4)."""
    return uuid.uuid4().hex


def build_get_work_tree_snapshot_rpc_request(*, request_id: str, task_id: str) -> str:
    """``RpcRequest.get_work_tree_snapshot`` JSON for ``dispatch_to_agent``.

    Pure (no I/O) so it is unit-testable in isolation, mirroring the dev-server
    RpcRequest builders.
    """
    return RpcRequest(
        request_id=request_id,
        get_work_tree_snapshot=GetWorkTreeSnapshotRequest(task_id=task_id),
    ).to_json()


def _snapshot_dir(task_id: str) -> Path:
    """Per-task snapshot directory under the shared clones volume."""
    return _snapshot_area().path(task_id)


@dataclass(frozen=True)
class SnapshotRooting:
    """Which coordinate system the snapshot arrived in, and how that was decided.

    ``segment`` is what Council must add so the task overlay lands where the base
    graph already is (D2); ``reason`` names the branch that produced it, because
    an empty segment has four different meanings and three of them are correct.
    """

    segment: str
    reason: str


def repo_segment_for_snapshot(
    member_names: Iterable[str], repo_names: Sequence[str],
) -> SnapshotRooting:
    """Read the ARRIVED tar against the project's repositories (D2).

    Derived from the artifact rather than from the stand-layout rule, on purpose.
    ``multi_repo_mode = len(inp.repos) >= 2`` decides the layout in
    ``TaskLifecycleWorkflow``, and restating that here would be a second copy of
    one rule — the shape this session has already had to collapse twice today,
    whose failure mode is a silently EMPTY overlay. Asking the tarball what it
    actually contains cannot drift from what was actually built.

    * a top-level entry that IS a repository -> the agent prefixed (container
      stand), and adding a second segment would put the tree one AHEAD of the
      changed set that addresses it;
    * exactly one repository and no such entry -> legacy stand, where the stand
      IS the repository and the tar is flat while the base carries the name;
    * no named repositories -> the clone root is itself the repository, so the
      base is flat too and nothing is owed;
    * anything else is UNDECIDABLE, and says so rather than guessing. Guessing
      here writes an overlay in the wrong coordinates, which reads downstream as
      "this task changed nothing".
    """
    named = [name for name in repo_names if name]
    if not named:
        return SnapshotRooting("", "the project's clone root is the repository")
    tops = {name.split("/", 1)[0] for name in member_names if name}
    if tops & set(named):
        return SnapshotRooting("", "the snapshot already names its repository")
    if len(named) == 1:
        return SnapshotRooting(named[0], "a legacy stand: the stand is the repository")
    return SnapshotRooting(
        "",
        f"undecidable: {len(named)} repositories and no top-level entry names one",
    )


async def _project_repo_names(project_id: str) -> list[str]:
    """The repository directory names the BASE graph is rooted on.

    Same source as ``resolve_repos_to_sync`` and the analysis root itself
    (``repo_tree(clones_dir, project_id, repo.name)``), so the segment compared
    here is the segment the base actually carries.

    Never raises: the overlay is best-effort on this road, and a state-service
    blip must cost the coordinates rather than the report. An empty list is
    answered "nothing owed", which is the pre-ADR-046 behaviour.
    """
    if not project_id:
        return []
    # Read inside `fetch_work_tree_snapshot`, so under that activity's allowance.
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(WORK_TREE_SNAPSHOT_BUDGET_S),
    )
    try:
        resp = await stub.get_project(GetProjectRequest(id=project_id))
    except Exception:  # noqa: BLE001 — see docstring
        logger.warning(
            "could not read project %s — the task snapshot keeps its own "
            "coordinates this pass",
            project_id, exc_info=True,
        )
        return []
    finally:
        await close_channel_safely(channel)
    return [r.name for r in resp.project.repositories]


def _tar_top_level_names(targz: bytes) -> list[str]:
    """Member names of a snapshot tar, or an empty list if it cannot be read.

    Unreadable is answered as "no names", which routes to "nothing owed" — the
    behaviour that shipped before the segment existed. The analysis step reads
    the same bytes and will fail loudly there if they are genuinely broken.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(targz), mode="r:gz") as tar:
            return tar.getnames()
    except (tarfile.TarError, OSError):
        logger.warning("could not read the snapshot tar to decide its rooting")
        return []


@activity.defn
async def fetch_work_tree_snapshot(
    task_id: str, vm_id: str, project_id: str = "",
) -> dict[str, Any]:
    """Fetch the task work-tree snapshot from the VM agent and stage it on disk.

    Dispatches ``GetWorkTreeSnapshot`` (T11.5.b) to the agent, then writes the
    returned tar.gz to ``<clones_dir>/task-analysis/<task_id>/<uuid>.tar.gz`` and
    returns the path (small, Temporal-safe). The analyze activity reads this path
    off the shared volume.
    """
    if not task_id:
        raise ApplicationError(
            "task_id is required",
            type=TASK_ANALYSIS_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    rpc_request_json = build_get_work_tree_snapshot_rpc_request(
        request_id=_new_request_id(), task_id=task_id,
    )
    dispatch_result = await dispatch_to_agent(
        vm_id, rpc_request_json, timeout_seconds=WORK_TREE_SNAPSHOT_BUDGET_S,
    )
    if dispatch_result.error:
        raise ApplicationError(
            f"agent.GetWorkTreeSnapshot failed: {dispatch_result.error}",
            type=TASK_ANALYSIS_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )
    rpc_response = parse_rpc_response(
        dispatch_result.rpc_response_json,
        error_type=TASK_ANALYSIS_INVALID_ARG_ERROR_TYPE,
    )
    # betterproto raises on direct access to an unset oneof member, so resolve
    # the set branch explicitly and assert it is the one we expect.
    branch_name, snapshot = betterproto.which_one_of(rpc_response, "payload")
    if branch_name != "get_work_tree_snapshot" or snapshot is None:
        raise ApplicationError(
            "agent reply missing get_work_tree_snapshot oneof branch "
            f"(got {branch_name!r})",
            type=TASK_ANALYSIS_INVALID_ARG_ERROR_TYPE,
            non_retryable=True,
        )

    snapshot_dir = _snapshot_dir(task_id)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = snapshot_dir / f"{_new_request_id()}.tar.gz"
    snapshot_path.write_bytes(snapshot.snapshot_targz)
    logger.info(
        "staged task work-tree snapshot: task=%s files=%d bytes=%d path=%s",
        task_id, snapshot.file_count, len(snapshot.snapshot_targz), snapshot_path,
    )
    # Decided HERE, where the tar and the project are both in hand, and carried
    # as data: the extraction and the changed-path list are two different steps
    # and must not each work the answer out for themselves (D2).
    rooting = repo_segment_for_snapshot(
        _tar_top_level_names(snapshot.snapshot_targz),
        await _project_repo_names(project_id),
    )
    logger.info(
        "task %s snapshot rooting: segment=%r (%s)",
        task_id, rooting.segment, rooting.reason,
    )

    # Small, Temporal-safe envelope — the bytes stay on the shared volume.
    return {
        "snapshot_path": str(snapshot_path),
        "head_sha": snapshot.head_sha,
        "file_count": snapshot.file_count,
        "repo_segment": rooting.segment,
    }


@activity.defn
async def cleanup_task_snapshot(snapshot_path: str) -> None:
    """Remove a staged snapshot tarball (best-effort, bounded to clones_dir).

    Called from the workflow's ``finally`` so a snapshot never lingers on the
    shared volume after analysis (success or failure). Refuses paths outside the
    ``task-analysis`` staging area — a guard against deleting arbitrary files if a
    bad path is ever threaded in.
    """
    area = _snapshot_area()
    resolved = area.contain(snapshot_path)
    if resolved is None:
        return
    resolved.unlink(missing_ok=True)
    # Drop the now-empty per-task dir too (ignore if other snapshots remain).
    parent = resolved.parent
    if parent != area.root.resolve() and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()


@activity.defn
async def sweep_orphan_task_snapshots() -> int:
    """Delete orphaned snapshot tarballs from the staging area (T11.5.c.3.a).

    ``cleanup_task_snapshot`` runs in ``TaskAnalysisWorkflow``'s ``finally`` and
    removes a tarball on the normal path — but that block is skipped if the
    workflow is cancelled or the worker crashes between snapshot-fetch and
    cleanup, leaking a multi-MB tarball onto the shared ``/clones`` volume. This
    periodic sweep is the durable backstop: it removes any tarball older than
    ``task_snapshot_orphan_max_age_seconds`` (an age safely above the longest
    legitimate snapshot lifetime, so an in-flight run is never touched) and
    prunes the per-task directories left empty afterwards.

    Returns the number of tarballs removed (surfaced as sweep telemetry).

    Layout swept: ``<clones_dir>/task-analysis/<task_id>/<uuid>.tar.gz`` (see
    ``_snapshot_dir`` / ``fetch_work_tree_snapshot``).
    """
    area = _snapshot_area()
    staging_root = area.root.resolve()
    if not staging_root.is_dir():
        # Nothing has ever been staged (fresh deploy) — no-op.
        return 0

    max_age = settings.task_snapshot_orphan_max_age_seconds
    now = time.time()
    removed = 0
    for tarball in staging_root.glob("*/*.tar.gz"):
        # Defence in depth: never act on a path that resolves outside the
        # staging root (e.g. via a symlinked per-task dir).
        if area.contain(tarball) is None:
            continue
        try:
            age = now - tarball.stat().st_mtime
        except OSError:
            # Raced with another sweep / cleanup that just unlinked it.
            continue
        if age > max_age:
            tarball.unlink(missing_ok=True)
            removed += 1

    # Prune per-task dirs left empty (either by this sweep or prior cleanups).
    for task_dir in staging_root.iterdir():
        if task_dir.is_dir() and not any(task_dir.iterdir()):
            task_dir.rmdir()

    if removed:
        logger.info(
            "Orphan snapshot sweep removed %d stale tarball(s) from %s",
            removed, staging_root,
        )
    return removed


@activity.defn
async def fetch_task_changed_paths(task_id: str, base_commit: str = "") -> list[str]:
    """Which files the task's work tree differs from its base by (ADR-061 §4).

    The overlay stores the DIFFERENCE, not the tree: a copy of the whole project
    per task stand is not a design anyone can run (§5). So the write needs a
    file list, and the snapshot is just bytes — it carries a file COUNT, not
    paths, and no ``.git`` to derive them from.

    task-workspace-service already computes this diff for the UI, so the list is
    read rather than recomputed: a second implementation of "what did this task
    change" would drift from the one the user is looking at.

    Renames contribute BOTH paths. The old path's nodes must leave the overlay
    and the new path's must enter it; keeping only one side leaves the overlay
    describing a file that no longer exists under that name.

    Never raises: a task-local report is the caller's product and must survive
    an unavailable diff. An empty list means no overlay is written, which is the
    safe direction — ``overlay_difference`` treats it as "nothing changed"
    rather than "everything did".
    """
    if not task_id:
        return []
    stub, channel = create_stub(
        TaskWorkspaceServiceStub, settings.task_workspace_service_host,
        timeout=deadline_for_budget(TASK_CHANGED_PATHS_BUDGET_S),
    )
    try:
        resp = await stub.get_task_diff(
            GetTaskDiffRequest(
                task_id=task_id,
                base_commit=base_commit,
                include_untracked=True,
            ),
        )
    except Exception:  # noqa: BLE001 — see docstring
        logger.warning(
            "could not read the task diff for %s — no overlay this pass",
            task_id, exc_info=True,
        )
        return []
    finally:
        await close_channel_safely(channel)

    paths: list[str] = []
    for f in resp.files:
        if f.path:
            paths.append(f.path)
        if f.old_path and f.old_path != f.path:
            paths.append(f.old_path)
    logger.info("task %s differs from its base by %d paths", task_id, len(paths))
    return paths


@activity.defn
async def persist_task_analysis(
    task_id: str,
    project_id: str,
    base_commit: str,
    head_sha: str,
    generated_at: str,
    report: dict[str, Any],
) -> dict[str, Any]:
    """Hand the task-local report to task-workspace-service for delta + storage.

    task-workspace-service owns the task-working-state domain (ADR-034) and the
    graph access to compute the real before/after smell delta vs main, then
    caches report+delta. Returns the delta counts so the workflow can surface
    introduced/resolved totals.
    """
    stub, channel = create_stub(
        TaskWorkspaceServiceStub, settings.task_workspace_service_host,
        timeout=deadline_for_budget(PERSIST_TASK_ANALYSIS_BUDGET_S),
    )
    try:
        resp = await stub.store_task_analysis_report(
            StoreTaskAnalysisReportRequest(
                task_id=task_id,
                project_id=project_id,
                head_sha=head_sha,
                base_commit=base_commit,
                generated_at=generated_at,
                report_json=json.dumps(report),
            ),
        )
    finally:
        await close_channel_safely(channel)

    delta = resp.report.delta
    return {
        "added": len(delta.added),
        "resolved": len(delta.resolved),
        "unchanged": delta.unchanged_count,
        "main_smell_count": delta.main_smell_count,
        "task_smell_count": delta.task_smell_count,
        "delta_available": delta.delta_available,
    }
