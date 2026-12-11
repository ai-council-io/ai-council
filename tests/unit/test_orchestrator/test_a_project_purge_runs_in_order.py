"""ProjectPurgeWorkflow on a real Temporal test server, its activities replaced by recorders (ADR-180).

What is pinned is the ORDER and the stops, because both are the fix:

* the deletion archives BEFORE it deletes anything, and a failed archive stops everything —
  "don't lose useful information" is this ordering;
* the project row goes LAST: the old gateway deleted it after a failed graph purge and answered
  204, leaving 78 204 nodes with no owner (2026-09-28);
* a step that runs out is written on the project as the step and its cause, and nothing after
  it runs;
* a clear archives nothing, purges only what the analysis marked, empties only the analysis's
  vector collections, keeps the row and drops its marker — handing state-service what the stores
  counted, so the person who asked sees that their knowledge was kept.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from orchestrator_service.activities.project_purge import (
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
    WritersStopped,
)
from orchestrator_service.workflows.project_purge import (
    OrphanDataSweepInput,
    OrphanDataSweepWorkflow,
    ProjectPurgeInput,
    ProjectPurgeOutcome,
    ProjectPurgeWorkflow,
)
from temporalio import activity
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-project-purge"
PID = "11111111-1111-1111-1111-111111111111"

_calls: list[tuple[str, Any]] = []
_fail: dict[str, str] = {}


def _step(name: str, arg: Any) -> None:  # noqa: ANN401
    _calls.append((name, arg))
    if name in _fail:
        # Non-retryable, so the test does not sit out the workflow's retry policy.
        raise ApplicationError(_fail[name], non_retryable=True)


@activity.defn(name="stop_project_writers")
async def _stop(project_id: str) -> WritersStopped:
    _step("stop_project_writers", project_id)
    return WritersStopped()


@activity.defn(name="archive_project_knowledge")
async def _archive(request: ArchiveRequest) -> ArchiveResult:
    _step("archive_project_knowledge", request)
    return ArchiveResult(archive_id="arch-1", knowledge_entries=14, conventions=29)


@activity.defn(name="purge_project_graph")
async def _graph(request: GraphPurgeRequest) -> GraphPurgeResult:
    _step("purge_project_graph", request)
    return GraphPurgeResult(deleted=1000, batches=1, kept=40, kept_authored=12)


@activity.defn(name="purge_project_vectors")
async def _vectors(request: VectorPurgeRequest) -> int:
    _step("purge_project_vectors", request)
    return 500


@activity.defn(name="remove_project_disk")
async def _disk(project_id: str) -> DiskRemoval:
    _step("remove_project_disk", project_id)
    return DiskRemoval(removed=[f"/clones/{project_id}"])


@activity.defn(name="purge_project_roles")
async def _roles(request: RolesPurgeRequest) -> int:
    _step("purge_project_roles", request)
    return 2


@activity.defn(name="delete_project_row")
async def _row(project_id: str) -> bool:
    _step("delete_project_row", project_id)
    return True


@activity.defn(name="finish_project_clear")
async def _finish(finish: ClearFinish) -> None:
    _step("finish_project_clear", finish)


@activity.defn(name="record_purge_failure")
async def _failure(failure: PurgeFailure) -> None:
    _step("record_purge_failure", failure)


@activity.defn(name="sweep_orphan_data")
async def _sweep() -> OrphanSweepResult:
    _step("sweep_orphan_data", None)
    return OrphanSweepResult()


@activity.defn(name="name_stalled_purges")
async def _stalled() -> StalledPurges:
    _step("name_stalled_purges", None)
    return StalledPurges()


_ACTIVITIES = [
    _stop, _archive, _graph, _vectors, _disk, _roles, _row, _finish, _failure, _sweep, _stalled,
]


@pytest.fixture(autouse=True)
def _reset() -> None:
    _calls.clear()
    _fail.clear()


async def _run(kind: str) -> ProjectPurgeOutcome:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE, workflows=[ProjectPurgeWorkflow], activities=_ACTIVITIES,
        )

        async def _serve() -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await worker.run()

        task = asyncio.create_task(_serve())
        try:
            return await env.client.execute_workflow(
                ProjectPurgeWorkflow.run,
                ProjectPurgeInput(
                    project_id=PID, kind=kind, requested_by="admin-1", company_id="co-1",
                ),
                id=f"test-purge-{kind}",
                task_queue=QUEUE,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _names() -> list[str]:
    return [name for name, _ in _calls]


class TestADeletion:
    async def test_it_archives_first_and_deletes_the_row_last(self) -> None:
        outcome = await _run("delete")

        assert _names() == [
            "stop_project_writers",
            "archive_project_knowledge",
            "purge_project_graph",
            "purge_project_vectors",
            "remove_project_disk",
            "purge_project_roles",
            "purge_project_graph",  # what was written while the deletion ran
            "delete_project_row",
        ]
        graph_scopes = [arg.scope for name, arg in _calls if name == "purge_project_graph"]
        assert graph_scopes == ["all", "all"]
        vectors = next(arg for name, arg in _calls if name == "purge_project_vectors")
        assert vectors.analysis_only is False
        roles = next(arg for name, arg in _calls if name == "purge_project_roles")
        assert (roles.company_id, roles.requested_by) == ("co-1", "admin-1")
        assert outcome.ok and outcome.archive_id == "arch-1"
        assert (outcome.nodes_deleted, outcome.points_deleted) == (2000, 500)

    async def test_a_failed_archive_stops_everything(self) -> None:
        _fail["archive_project_knowledge"] = "rag-service is unreachable"

        outcome = await _run("delete")

        assert _names() == [
            "stop_project_writers", "archive_project_knowledge", "record_purge_failure",
        ]
        failure = _calls[-1][1]
        assert "nothing was deleted" in failure.error
        assert "rag-service is unreachable" in failure.error
        assert not outcome.ok and outcome.error == failure.error

    async def test_a_failed_graph_purge_keeps_the_row_and_says_why(self) -> None:
        _fail["purge_project_graph"] = "graph-service timed out"

        outcome = await _run("delete")

        assert "delete_project_row" not in _names()
        assert _names()[-1] == "record_purge_failure"
        assert outcome.error.startswith("Deleting the project's graph data did not finish")
        assert "graph-service timed out" in outcome.error


class TestAClear:
    async def test_it_takes_only_the_analysis_and_keeps_the_project(self) -> None:
        outcome = await _run("clear")

        assert _names() == [
            "stop_project_writers",
            "purge_project_graph",
            "purge_project_vectors",
            "finish_project_clear",
        ]
        graph = next(arg for name, arg in _calls if name == "purge_project_graph")
        vectors = next(arg for name, arg in _calls if name == "purge_project_vectors")
        assert graph.scope == "analysis" and vectors.analysis_only is True
        assert outcome.ok
        assert (outcome.nodes_kept, outcome.nodes_kept_authored) == (40, 12)
        finish = _calls[-1][1]
        assert (
            finish.project_id, finish.requested_by, finish.nodes_deleted, finish.nodes_kept,
            finish.nodes_kept_authored, finish.points_deleted,
        ) == (PID, "admin-1", 1000, 40, 12, 500)


class TestTheScheduledSweep:
    async def test_it_reports_orphans_then_names_purges_that_stopped_without_a_word(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client, task_queue=QUEUE, workflows=[OrphanDataSweepWorkflow],
                activities=_ACTIVITIES,
            )

            async def _serve() -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    await worker.run()

            task = asyncio.create_task(_serve())
            try:
                await env.client.execute_workflow(
                    OrphanDataSweepWorkflow.run, OrphanDataSweepInput(),
                    id="test-orphan-sweep", task_queue=QUEUE,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert _names() == ["sweep_orphan_data", "name_stalled_purges"]
