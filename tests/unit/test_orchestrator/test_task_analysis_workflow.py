"""Tests for TaskAnalysisWorkflow (T11.5.c.2.a).

Time-skipping test server with mock activities. Two Workers: the orchestrator
queue (workflow + fetch/cleanup) and the analysis-worker queue (analyze). Mirrors
the cross-queue harness in ``test_evaluate_outcomes_workflow.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from ai_council_shared.analysis_contract import TaskSnapshotAnalysisInput
from orchestrator_service.workflows.task_analysis import (
    ANALYSIS_WORKER_QUEUE,
    TaskAnalysisInput,
    TaskAnalysisOutput,
    TaskAnalysisWorkflow,
)
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

ORCH_QUEUE = "test-orch"

_fetch_calls: list[tuple[str, str, str]] = []
_analyze_calls: list[tuple[str, str, list[str] | None, str]] = []
_cleanup_calls: list[str] = []
_changed_paths_calls: list[tuple[str, str]] = []
_analyze_overlay_args: list[tuple[str, list[str]]] = []
_analyze_segments: list[str] = []
#: What `mock_fetch` reports as the segment Council owes. A list so one test
#: can steer it without redefining the activity: the default "app" is the
#: legacy-stand answer, and pushing "" gives the container-stand control.
_fetch_segment: list[str] = []
_persist_calls: list[tuple[str, str, str, str, str, dict[str, Any]]] = []
_analyze_should_fail = False

_SNAP_PATH = "/clones/task-analysis/task-7/abc.tar.gz"
_REPORT = {"format_version": "1.1", "summary": {"smells": 2}}
_DELTA = {
    "added": 1, "resolved": 2, "unchanged": 3,
    "main_smell_count": 5, "task_smell_count": 4, "delta_available": True,
}


@activity.defn(name="fetch_work_tree_snapshot")
async def mock_fetch(task_id: str, vm_id: str, project_id: str = "") -> dict[str, Any]:
    _fetch_calls.append((task_id, vm_id, project_id))
    # `repo_segment` is what the real activity answers after reading the tar
    # against the project's repositories (D2). "app" here, not "", so the
    # threading below is asserted on a value that can be told from a default.
    return {
        "snapshot_path": _SNAP_PATH,
        "head_sha": "deadbeef",
        "file_count": 5,
        "repo_segment": _fetch_segment[0] if _fetch_segment else "app",
    }


@activity.defn(name="run_task_snapshot_analysis")
async def mock_analyze(job: TaskSnapshotAnalysisInput) -> dict[str, Any]:
    _analyze_calls.append(
        (job.snapshot_path, job.project_id, job.languages, job.generated_at),
    )
    # The overlay identity travels with the analysis (ADR-061 §4).
    _analyze_overlay_args.append((job.task_id, list(job.changed_paths or [])))
    _analyze_segments.append(job.repo_segment)
    if _analyze_should_fail:
        raise RuntimeError("analysis failed")
    return _REPORT


@activity.defn(name="cleanup_task_snapshot")
async def mock_cleanup(snapshot_path: str) -> None:
    _cleanup_calls.append(snapshot_path)


@activity.defn(name="persist_task_analysis")
async def mock_persist(
    task_id: str, project_id: str, base_commit: str,
    head_sha: str, generated_at: str, report: dict[str, Any],
) -> dict[str, int]:
    _persist_calls.append(
        (task_id, project_id, base_commit, head_sha, generated_at, report),
    )
    return _DELTA


@activity.defn(name="fetch_task_changed_paths")
async def mock_changed_paths(task_id: str, base_commit: str) -> list[str]:
    """The overlay needs a file list; the snapshot carries only a count."""
    _changed_paths_calls.append((task_id, base_commit))
    return ["src/app.py"]


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _analyze_should_fail
    _fetch_calls.clear()
    _analyze_calls.clear()
    _cleanup_calls.clear()
    _persist_calls.clear()
    _changed_paths_calls.clear()
    _analyze_overlay_args.clear()
    _analyze_segments.clear()
    _fetch_segment.clear()
    _analyze_should_fail = False


async def _run(
    env: WorkflowEnvironment, inp: TaskAnalysisInput,
) -> TaskAnalysisOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    orch = Worker(
        env.client, task_queue=ORCH_QUEUE,
        workflows=[TaskAnalysisWorkflow],
        activities=[
            mock_fetch, mock_cleanup, mock_persist, mock_changed_paths,
        ],
    )
    analysis = Worker(
        env.client, task_queue=ANALYSIS_WORKER_QUEUE,
        activities=[mock_analyze],
    )
    t1 = asyncio.create_task(_worker_run(orch))
    t2 = asyncio.create_task(_worker_run(analysis))
    try:
        return await env.client.execute_workflow(
            TaskAnalysisWorkflow.run, inp,
            id="test-task-analysis", task_queue=ORCH_QUEUE,
        )
    finally:
        t1.cancel()
        t2.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)


class TestHappyPath:
    @pytest.mark.asyncio
    async def test_fetch_analyze_persist_cleanup(self) -> None:
        inp = TaskAnalysisInput(
            task_id="task-7", project_id="proj-9", vm_id="vm-1",
            languages=["python"], base_commit="base0",
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, inp)

        assert out.report == _REPORT
        assert out.head_sha == "deadbeef"
        assert out.file_count == 5
        # Delta from task-workspace-service surfaced on the output.
        assert out.delta == _DELTA
        # Snapshot fetched once with the right args. The project travels too:
        # it is what lets the activity say which coordinates the tar arrived in.
        assert _fetch_calls == [("task-7", "vm-1", "proj-9")]
        # Analyze ran against the staged path, args threaded, deterministic ts.
        assert len(_analyze_calls) == 1
        snap_path, project_id, languages, generated_at = _analyze_calls[0]
        assert snap_path == _SNAP_PATH
        assert project_id == "proj-9"
        assert languages == ["python"]
        assert generated_at  # workflow.now() ISO string, non-empty
        # Persist got the report + threaded identity (head_sha from snapshot).
        assert len(_persist_calls) == 1
        p_task, p_proj, p_base, p_head, p_gen, p_report = _persist_calls[0]
        assert (p_task, p_proj, p_base, p_head) == (
            "task-7", "proj-9", "base0", "deadbeef",
        )
        assert p_gen == generated_at
        assert p_report == _REPORT
        # Cleanup ran with the staged path.
        assert _cleanup_calls == [_SNAP_PATH]


class TestCleanupOnFailure:
    @pytest.mark.asyncio
    async def test_cleanup_runs_even_when_analysis_fails(self) -> None:
        global _analyze_should_fail
        _analyze_should_fail = True
        inp = TaskAnalysisInput(task_id="task-7", project_id="p", vm_id="vm-1")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            with pytest.raises(WorkflowFailureError):
                await _run(env, inp)

        # finally-block cleanup still fired despite the analysis failure.
        assert _cleanup_calls == [_SNAP_PATH]
        # Persist is downstream of a successful analyze — never reached here.
        assert _persist_calls == []


@pytest.mark.asyncio
class TestTheTaskOverlayReachesTheAnalysis:
    """ADR-061 §4/B4.1.b. The task's graph is the only description Council has
    of the code an agent is actually looking at; a file list dropped anywhere on
    this path leaves the `working` layer empty and nothing says so."""

    async def test_the_changed_paths_are_fetched_for_the_task(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, TaskAnalysisInput(
                task_id="task-7", project_id="proj-1", vm_id="vm-1",
                base_commit="base-sha",
            ))

        assert _changed_paths_calls == [("task-7", "base-sha")]

    async def test_they_reach_the_analysis_with_the_task_id(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, TaskAnalysisInput(
                task_id="task-7", project_id="proj-1", vm_id="vm-1",
            ))

        # D2: the repository segment the activity reported moves BOTH halves —
        # the tree the worker extracts and the list that addresses it. Prefixing
        # one and not the other yields an EMPTY overlay, which reads downstream
        # as "this task changed nothing" rather than as a broken computation.
        assert _analyze_overlay_args == [("task-7", ["app/src/app.py"])]
        assert _analyze_segments == ["app"]

    async def test_a_snapshot_that_owes_no_segment_changes_nothing(self) -> None:
        """The control, and not a formality: on a container stand the agent has
        already prefixed both halves, and a second segment would put the tree
        one AHEAD of the list — the same empty overlay, opposite cause."""
        _fetch_segment.append("")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, TaskAnalysisInput(
                task_id="task-7", project_id="proj-1", vm_id="vm-1",
            ))

        assert _analyze_overlay_args == [("task-7", ["src/app.py"])]
        assert _analyze_segments == [""]
