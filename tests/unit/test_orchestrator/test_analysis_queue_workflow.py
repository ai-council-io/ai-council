"""Tests for ``AnalysisQueueWorkflow`` — the per-project analysis queue.

Two concurrent analyses of one project clone into the same ``/clones/<id>``
directory and write the same Neo4j/Qdrant partitions. On 2026-07-09 twenty-seven
of them ran at once and destroyed each other's data. The queue serialises them.

The workflow is IMMORTAL by design (it only ever ``continue_as_new``s), so these
tests drive it with signals + time skipping and terminate the handle at teardown
— the pattern established by ``test_apoc_export_debouncer.py``.

Child workflows cannot mutate test-module state (they run inside the sandbox),
so the fake child relays its lifecycle out through a real activity, exactly as
``test_project_main_poll_workflow.py`` does.
"""
from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest
from temporalio import activity, workflow
from temporalio.client import WorkflowHandle
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

# This module DEFINES a workflow (the fake child below), so the sandbox re-imports the whole
# module to validate it — including these imports. Passed through exactly as the production
# workflow modules pass their activity imports: an activity module is not deterministic code, and
# the sandbox rejects what it reaches (since 2026-09-21 `clone_repo` imports the orchestrator's
# metrics, and `prometheus_client` subclasses a urllib handler at import time).
with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.resolve_analyze_input import ResolvedAnalyzeInput
    from orchestrator_service.analysis_request import (
        ACTIVE_JOB_IDS_QUERY,
        ENQUEUE_SIGNAL,
        QUEUE_WORKFLOW_TYPE,
        AnalysisQueueInput,
        AnalysisRequestSpec,
        AnalyzeProjectInput,
    )
    from orchestrator_service.workflows.analysis_queue import AnalysisQueueWorkflow
    from orchestrator_service.workflows.analyze_project import AnalyzeProjectOutput

    from tests.waiting import wait_until, wait_until_awaited

QUEUE = "test-analysis-queue"
PROJECT = "proj-1"

# Ordered log of what actually happened, written by activities (which run
# OUTSIDE the workflow sandbox and so may touch module state).
_events: list[str] = []
# Job status writes: (job_id, status, error_message)
_job_writes: list[tuple[str, str, str]] = []
# Projects the resolve activity should report as deleted.
_gone_projects: set[str] = set()
# How many repositories the resolve step reports — proves late resolve.
_repo_count: list[int] = [0]
# When set, the RUNNING stamp blocks, opening the cancel window under test.
_stall_running_mark: list[bool] = [False]


@activity.defn(name="resolve_analyze_input")
async def fake_resolve(spec: AnalysisRequestSpec) -> ResolvedAnalyzeInput:
    _events.append(f"resolve:{spec.job_id}:repos={_repo_count[0]}")
    if spec.project_id in _gone_projects:
        return ResolvedAnalyzeInput(
            input=AnalyzeProjectInput(project_id=spec.project_id, repository_url=""),
            project_gone=True,
            error="project was deleted while the analysis was queued",
        )
    return ResolvedAnalyzeInput(
        input=AnalyzeProjectInput(
            project_id=spec.project_id,
            repository_url="",
            job_id=spec.job_id,
            mode=spec.mode,
            repos_resolved=True,
        ),
    )


@activity.defn(name="update_job_progress")
async def fake_update_job_progress(
    job_id: str,
    status: str,
    current_layer: str = "",
    progress: float = 0.0,
    error_message: str = "",
    repo_heads_json: str = "",
    notices: list[str] | None = None,
    commits_json: str = "",
) -> dict[str, bool]:
    _job_writes.append((job_id, status, error_message))
    _events.append(f"mark:{status}:{job_id}")
    if status == "running" and _stall_running_mark[0]:
        # Hold the RUNNING stamp open so a cancel can land in that window.
        await asyncio.sleep(0.4)
    return {"success": True}


@activity.defn(name="record_child")
async def record_child(event: str) -> None:
    _events.append(event)


@workflow.defn(name="AnalyzeProjectWorkflow")
class FakeAnalyzeProjectWorkflow:
    """Stand-in registered under the real name so the queue's child start resolves.

    Reports start/end through an activity and holds the slot briefly, so a
    parallel drain would interleave the events (``start:1, start:2, …``) instead
    of nesting them. A job id starting with ``fail`` raises, exercising the
    queue's failure isolation.

    The hold is a short REAL delay rather than a long virtual one: the test
    environment's time skipping does not advance a timer that lives inside a
    child workflow, so a 30 s ``workflow.sleep`` here would hang the suite.
    """

    @workflow.run
    async def run(self, inp: AnalyzeProjectInput) -> AnalyzeProjectOutput:
        job = inp.job_id or "?"
        await workflow.execute_activity(
            record_child, f"start:{job}",
            start_to_close_timeout=timedelta(seconds=10),
        )
        await workflow.sleep(timedelta(milliseconds=80))
        if job.startswith("fail"):
            await workflow.execute_activity(
                record_child, f"boom:{job}",
                start_to_close_timeout=timedelta(seconds=10),
            )
            raise ApplicationError(f"boom for {job}")
        await workflow.execute_activity(
            record_child, f"end:{job}",
            start_to_close_timeout=timedelta(seconds=10),
        )
        return AnalyzeProjectOutput(
            project_id=inp.project_id, status="completed",
            layers_completed=[], errors=[],
        )


@pytest.fixture(autouse=True)
def _reset() -> None:
    _events.clear()
    _job_writes.clear()
    _gone_projects.clear()
    _repo_count[0] = 0
    _stall_running_mark[0] = False


def _spec(job_id: str, request_key: str | None = None) -> AnalysisRequestSpec:
    return AnalysisRequestSpec(
        project_id=PROJECT,
        job_id=job_id,
        request_key=request_key or job_id,
    )


def _incremental(job_id: str, request_key: str | None = None) -> AnalysisRequestSpec:
    """A request that names its own change set, so the coalescer leaves it alone.

    Used below wherever the subject is the queue's ORDERING, failure isolation or
    observability rather than its coalescing. Since `analysis-queue-coalesce` a second
    WHOLE-PROJECT request waiting behind an identical one is marked `covered by queued job
    <id>` (`TestCoalescing`), so two `_spec()` calls in a row no longer produce two analyses
    — those tests would silently start measuring the coalescer instead of what they are named
    for. An incremental request names files the other one will not look at, which is a
    different question and still runs.

    It also removes a race that the old shape only usually won: whether the first request had
    left `_pending` by the time the second arrived decided whether the second was covered.
    """
    return AnalysisRequestSpec(
        project_id=PROJECT,
        job_id=job_id,
        request_key=request_key or job_id,
        changed_files=[f"{job_id}.py"],
    )


async def _start(
    env: WorkflowEnvironment,
    start_spec: AnalysisRequestSpec | None = None,
) -> tuple[WorkflowHandle, asyncio.Task]:
    """Boot a worker and start the queue.

    ``start_spec`` reproduces production's signal-with-start: every enqueue goes
    through ``start_workflow(..., start_signal="enqueue")``, so the very first
    request arrives as a signal delivered WITH the start.
    """
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalysisQueueWorkflow, FakeAnalyzeProjectWorkflow],
        activities=[fake_resolve, fake_update_job_progress, record_child],
    )
    worker_task = asyncio.create_task(_worker_run(worker))
    extra: dict[str, object] = {}
    if start_spec is not None:
        extra = {"start_signal": "enqueue", "start_signal_args": [start_spec]}
    handle = await env.client.start_workflow(
        AnalysisQueueWorkflow.run,
        AnalysisQueueInput(project_id=PROJECT),
        id=f"analysis-queue-{uuid.uuid4()}",
        task_queue=QUEUE,
        **extra,  # type: ignore[arg-type]
    )
    return handle, worker_task


async def _start_with_input(
    env: WorkflowEnvironment, inp: AnalysisQueueInput,
) -> tuple[WorkflowHandle, asyncio.Task]:
    """Start the queue with an explicit input — models a rotated (CAN'd) run."""
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalysisQueueWorkflow, FakeAnalyzeProjectWorkflow],
        activities=[fake_resolve, fake_update_job_progress, record_child],
    )
    worker_task = asyncio.create_task(_worker_run(worker))
    handle = await env.client.start_workflow(
        AnalysisQueueWorkflow.run,
        inp,
        id=f"analysis-queue-{uuid.uuid4()}",
        task_queue=QUEUE,
    )
    return handle, worker_task


async def _teardown(handle: WorkflowHandle, worker_task: asyncio.Task) -> None:
    with contextlib.suppress(Exception):
        await handle.terminate()
    worker_task.cancel()
    await asyncio.gather(worker_task, return_exceptions=True)


def _queue_trace() -> dict[str, list]:
    """What the queue had done when a wait gave up.

    It is what told a lost race from a broken dedup on 2026-09-07, so every wait here quotes it.
    """
    return {"events": list(_events), "writes": list(_job_writes)}


async def _wait_for_async(predicate: Callable[[], Awaitable[bool]]) -> None:
    """``_wait_for`` for a predicate that must itself be awaited (a query)."""
    await wait_until_awaited(predicate, "the queue's own answer", evidence=_queue_trace)


async def _wait_for_key_release(handle: WorkflowHandle, job_id: str) -> None:
    """Wait until the QUEUE itself says it no longer owns ``job_id``.

    `end:<job>` is NOT this. That event is written by an activity INSIDE the
    child, and the parent frees the dedup key in its drain loop's `finally`,
    strictly afterwards. A test that enqueues the next request on the same key
    as soon as `end:` appears is racing a release it has no ordering with — and
    when it loses, the queue correctly drops the new request as a duplicate and
    the test reports a product defect that is not there.

    Measured 2026-09-07, release-2026-09-07-1946-x86-64-v2: this cost a release,
    and the reproduction needed load to show at all (1 failure in 12 runs under
    32 busy loops on 16 cores; 0 in 12 unloaded). `active_job_ids` reads
    `_active_keys` — the very map the release deletes from — so waiting on it
    waits for the thing itself rather than for a sign of it.
    """

    async def released() -> bool:
        return job_id not in await handle.query(AnalysisQueueWorkflow.active_job_ids)

    await _wait_for_async(released)


async def _wait_for(predicate: Callable[[], bool]) -> None:
    await wait_until(predicate, "the queue to get there", evidence=_queue_trace)


@pytest.mark.asyncio
class TestSignalWithStart:
    """Every enqueue is a signal-with-start — including the very first one.

    Regression (found on live containers, invisible to the earlier tests which
    started the workflow and only THEN signalled): Temporal runs a signal
    handler delivered with the start BEFORE the workflow's ``run`` body. A
    ``run`` that assigns ``self._pending = list(inp.pending)`` therefore wipes
    the request that created the queue, and its job hangs in PENDING forever.
    """

    async def test_request_delivered_with_the_start_is_not_lost(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, start_spec=_spec("job-1"))
            try:
                await _wait_for(lambda: "end:job-1" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-1" in _events
        assert ("job-1", "running", "") in _job_writes

    async def test_start_signal_then_later_signal_run_in_order(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env, start_spec=_spec("job-1"))
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        children = [e for e in _events if e.startswith(("start:", "end:"))]
        assert children == ["start:job-1", "end:job-1", "start:job-2", "end:job-2"]

    async def test_start_signal_key_is_registered_for_dedup(self) -> None:
        """The wiped request also lost its key, so a duplicate would sneak in."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(
                env, start_spec=_spec("job-1", "nightly-20260709"),
            )
            try:
                await _wait_for(lambda: "start:job-1" in _events)
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-2", "nightly-20260709"),
                )
                await _wait_for(lambda: "end:job-1" in _events)
                await asyncio.sleep(0.3)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-2" not in _events


class TestTheQueueAnswersToItsWireNames:
    """Activities start, signal and query the queue by name, without importing the workflow (RF-3.1).

    The names are recorded in the histories of queues already running, so they are pinned as they
    were when the workflow declared itself by its class and method names.
    """

    def test_the_names_are_the_ones_running_queues_were_started_under(self) -> None:
        assert (QUEUE_WORKFLOW_TYPE, ENQUEUE_SIGNAL, ACTIVE_JOB_IDS_QUERY) == (
            "AnalysisQueueWorkflow", "enqueue", "active_job_ids",
        ), "a renamed type or signal no longer matches the histories of running queues"

    @pytest.mark.asyncio
    async def test_a_queue_started_and_asked_by_name_runs_the_request_and_answers(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[AnalysisQueueWorkflow, FakeAnalyzeProjectWorkflow],
                activities=[fake_resolve, fake_update_job_progress, record_child],
            )
            async with worker:
                handle = await env.client.start_workflow(
                    QUEUE_WORKFLOW_TYPE,
                    AnalysisQueueInput(project_id=PROJECT),
                    id=f"analysis-queue-{uuid.uuid4()}",
                    task_queue=QUEUE,
                    start_signal=ENQUEUE_SIGNAL,
                    start_signal_args=[_spec("job-1")],
                )
                try:
                    await _wait_for(lambda: "end:job-1" in _events)
                    answer = await handle.query(ACTIVE_JOB_IDS_QUERY, result_type=list[str])
                finally:
                    with contextlib.suppress(Exception):
                        await handle.terminate()

        assert "start:job-1" in _events, "the request signalled by name never reached the queue"
        assert isinstance(answer, list)


@pytest.mark.asyncio
class TestQueueSerialises:
    async def test_two_requests_run_one_after_another(self) -> None:
        """The core guarantee: never two analyses of one project at once."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        children = [e for e in _events if e.startswith(("start:", "end:"))]
        assert children == ["start:job-1", "end:job-1", "start:job-2", "end:job-2"]

    async def test_resolve_happens_per_request_not_at_enqueue(self) -> None:
        """Late resolve: each drain reads the project as it is THEN.

        Both requests are enqueued while the project has 1 repo; by the time
        the second one drains it has 26. The second analysis must see 26.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _repo_count[0] = 1
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "start:job-1" in _events)
                # Repositories added while job-2 waits in the queue.
                _repo_count[0] = 26
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "resolve:job-1:repos=1" in _events
        assert "resolve:job-2:repos=26" in _events

    async def test_job_flipped_to_running_before_child_starts(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: "end:job-1" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert ("job-1", "running", "") in _job_writes


@pytest.mark.asyncio
class TestFailureIsolation:
    async def test_failing_analysis_does_not_stall_the_queue(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("fail-1"))
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "boom:fail-1" in _events
        assert "end:job-2" in _events

    async def test_deleted_project_fails_the_job_and_drains_on(self) -> None:
        """A queued job whose project vanished must never hang in PENDING."""
        _gone_projects.add(PROJECT)
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(
                    lambda: any(w[0] == "job-1" and w[1] == "failed" for w in _job_writes),
                )
                # The queue survives and still drains the next request.
                _gone_projects.clear()
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-2"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        failed = [w for w in _job_writes if w[0] == "job-1" and w[1] == "failed"]
        assert failed, _job_writes
        assert "deleted" in failed[0][2]
        # No child was ever started for the dead project.
        assert "start:job-1" not in _events


@pytest.mark.asyncio
class TestDeduplication:
    async def test_same_request_key_while_pending_is_dropped(self) -> None:
        """A re-fire of the SAME trigger collapses (nightly/poll semantics)."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-1", "nightly-20260709"),
                )
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-2", "nightly-20260709"),
                )
                await _wait_for(lambda: "end:job-1" in _events)
                await asyncio.sleep(0.3)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-2" not in _events
        # The dropped duplicate is marked, not left hanging in PENDING.
        assert ("job-2", "cancelled", "duplicate request (nightly-20260709)") in _job_writes

    async def test_unique_keys_do_not_collapse_when_the_requests_differ(self) -> None:
        """Key dedup fires on the KEY, and must not swallow requests that ask different things.

        This test used to read "the user's 26 add-repository triggers are NOT duplicates" and
        to drive three whole-project requests. That half of the promise is deliberately
        reversed — see `TestCoalescing`, which now owns the 26-trigger case. What survives,
        and is what this test is for, is that key dedup itself judges the KEY and nothing
        else: three distinct change sets are three distinct questions.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                for i in range(1, 4):
                    await handle.signal(
                        AnalysisQueueWorkflow.enqueue, _incremental(f"job-{i}"),
                    )
                await _wait_for(lambda: "end:job-3" in _events)
            finally:
                await _teardown(handle, worker_task)

        starts = [e for e in _events if e.startswith("start:")]
        assert starts == ["start:job-1", "start:job-2", "start:job-3"]

    async def test_key_released_after_terminal_state(self) -> None:
        """Tomorrow's nightly reuses today's key shape; it must not be blocked."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1", "k"))
                await _wait_for(lambda: "end:job-1" in _events)
                # The child is done; the parent has not necessarily let go yet.
                await _wait_for_key_release(handle, "job-1")
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-2", "k"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-2" in _events

    async def test_reenqueue_of_the_same_job_is_an_idempotent_noop(self) -> None:
        """An activity retry re-signals the SAME request. It must not be treated
        as a duplicate of itself.

        The nightly sweep's ``enqueue_and_await_analysis`` re-signals with the
        same ``job_id`` + ``request_key`` after a worker restart. Marking that
        job ``cancelled`` would (a) report a running analysis as cancelled and
        (b) free the sweep's semaphore slot early, letting a fourth same-owner
        analysis start and mint the GitLab token concurrently — the very
        incident this queue exists to prevent.
        """
        _stall_running_mark[0] = True  # keep job-1 draining long enough
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-1", "nightly-1"),
                )
                await _wait_for(lambda: "mark:running:job-1" in _events)
                # The retry: identical spec, while the first is still draining.
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-1", "nightly-1"),
                )
                await _wait_for(lambda: "end:job-1" in _events)
            finally:
                await _teardown(handle, worker_task)

        cancels = [w for w in _job_writes if w[1] == "cancelled"]
        assert cancels == [], f"the running job was cancelled by its own retry: {cancels}"
        # And it ran exactly once.
        assert [e for e in _events if e.startswith("start:")] == ["start:job-1"]

    async def test_different_job_on_the_same_key_is_still_dropped(self) -> None:
        """A genuinely different job colliding on a stable key IS a duplicate."""
        _stall_running_mark[0] = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-1", "nightly-1"),
                )
                await _wait_for(lambda: "mark:running:job-1" in _events)
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-2", "nightly-1"),
                )
                await _wait_for(lambda: "end:job-1" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert ("job-2", "cancelled", "duplicate request (nightly-1)") in _job_writes
        assert "start:job-2" not in _events


@pytest.mark.asyncio
class TestCancellation:
    async def test_cancel_removes_a_queued_request(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "start:job-1" in _events)
                await handle.signal(AnalysisQueueWorkflow.cancel_request, "job-2")
                await asyncio.sleep(0.3)
                # A cancelled request must leave the queue immediately: an
                # operator reading the queue must not see a phantom entry.
                assert await handle.query(AnalysisQueueWorkflow.pending_keys) == []
                await _wait_for(lambda: "end:job-1" in _events)
                await asyncio.sleep(0.3)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-2" not in _events
        assert ("job-2", "cancelled", "cancelled while queued") in _job_writes

    async def test_cancelled_key_is_released_for_reuse(self) -> None:
        """Cancelling a queued nightly must not block tonight's real run."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-2", "nightly-1"),
                )
                await _wait_for(lambda: "start:job-1" in _events)
                await handle.signal(AnalysisQueueWorkflow.cancel_request, "job-2")
                # Ordered by signal delivery today — `cancel_request` frees the
                # key before its first await — so this is hardening, not a fix:
                # it states the precondition instead of resting on where the
                # release happens to sit inside the handler.
                await _wait_for_key_release(handle, "job-2")
                await _wait_for(lambda: "end:job-1" in _events)
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue, _spec("job-3", "nightly-1"),
                )
                await _wait_for(lambda: "end:job-3" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-2" not in _events
        assert "start:job-3" in _events

    async def test_cancel_of_unknown_job_is_a_noop(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.cancel_request, "nope")
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: "end:job-1" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "end:job-1" in _events

    async def test_cancel_landing_while_stamping_running_stops_the_child(self) -> None:
        """The last window before the child starts must still honour a cancel.

        Otherwise the user cancels, ``cancel_analysis``'s direct child-cancel
        hits NOT_FOUND (the child does not exist yet), and the analysis then
        starts and runs to completion — cancelled on paper only.
        """
        _stall_running_mark[0] = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: "mark:running:job-1" in _events)
                await handle.signal(AnalysisQueueWorkflow.cancel_request, "job-1")
                await _wait_for(
                    lambda: any(
                        w[0] == "job-1" and w[1] == "cancelled" for w in _job_writes
                    ),
                )
                await asyncio.sleep(0.3)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-1" not in _events

    async def test_cancelled_jobs_survive_history_rotation(self) -> None:
        """``continue_as_new`` must carry cancellations, not just pending work.

        A cancel that arrived before its request was enqueued lives only in
        ``_cancelled``; dropping it on rotation would run a cancelled analysis.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start_with_input(
                env,
                AnalysisQueueInput(
                    project_id=PROJECT,
                    pending=[_spec("job-1"), _spec("job-2")],
                    cancelled=["job-1"],
                ),
            )
            try:
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert "start:job-1" not in _events
        assert ("job-1", "cancelled", "cancelled while queued") in _job_writes
        assert "start:job-2" in _events


@pytest.mark.asyncio
class TestObservability:
    async def test_pending_keys_query(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "start:job-1" in _events)
                pending = await handle.query(AnalysisQueueWorkflow.pending_keys)
                assert pending == ["job-2"]
            finally:
                await _teardown(handle, worker_task)

    async def test_active_job_ids_covers_the_draining_one_too(self) -> None:
        """The answer the reconciliation sweep depends on.

        A job whose child workflow does not exist yet is indistinguishable, from
        Temporal's side, from a job whose workflow died — and no age floor
        separates them, because a backlog outlasts any floor. So the queue is
        asked, and it must name BOTH the requests still waiting and the one it is
        draining right now: the draining job is exactly the one in the window
        between "row says running" and "child exists", which is where a sweep
        that trusted absence would close a live analysis.

        ``pending_keys`` cannot serve this — a sweep's key is
        ``nightly-<day>``, not its job id — which is why the sweep needs a query
        of its own.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(
                    AnalysisQueueWorkflow.enqueue,
                    _spec("job-1", request_key="nightly-20260818"),
                )
                await handle.signal(AnalysisQueueWorkflow.enqueue, _incremental("job-2"))
                await _wait_for(lambda: "start:job-1" in _events)

                active = await handle.query(AnalysisQueueWorkflow.active_job_ids)
                # job-1 is draining, job-2 is waiting: both are the queue's.
                assert active == ["job-1", "job-2"]
                # And the draining one is invisible to the key query, which is
                # the whole reason this query exists.
                assert "job-1" not in await handle.query(
                    AnalysisQueueWorkflow.pending_keys,
                )
            finally:
                await _teardown(handle, worker_task)

    async def test_active_job_ids_releases_a_finished_job(self) -> None:
        """A row the queue no longer owns is a row the sweep may judge."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: "end:job-1" in _events)

                # The job id is released in the drain loop's ``finally``, just
                # after the child returns, so poll the query itself rather than
                # racing it.
                async def _released() -> bool:
                    return await handle.query(
                        AnalysisQueueWorkflow.active_job_ids,
                    ) == []

                await _wait_for_async(_released)
            finally:
                await _teardown(handle, worker_task)


@pytest.mark.asyncio
class TestCoalescing:
    """A whole-project analysis already WAITING covers the next one asked for.

    Production, 2026-09-17: `big-crm` ran 21 analyses in a day and the queue resolved
    eleven of them to the same head. Each was honest work by this queue — it had been asked
    eleven times — but a whole-project request that is still WAITING will read the project at
    drain time (ADR-052's late resolve), so a second one queued behind it analyses the same tree
    for the same answer.

    This reverses one line of ADR-052 deliberately: "N clicks -> N honest analyses" held while
    the queue could not tell what a request asked for. It now can, and only the whole-project
    shape collapses — an incremental request names files the other one will not look at, and a
    request pinned to a commit names a head the other one will not resolve to.

    A RUNNING analysis covers nothing: it read the project before the newer request existed.
    """

    async def test_a_whole_project_request_is_covered_by_the_one_already_waiting(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True  # hold job-1 in its RUNNING stamp
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: ("job-1", "running", "") in _job_writes)
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-2"))
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-3"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert ("job-3", "cancelled", "covered by queued job job-2") in _job_writes
        assert [e for e in _events if e.startswith("start:")] == ["start:job-1", "start:job-2"], (
            "the covered request must not run, and the covering one must"
        )

    async def test_the_twenty_six_add_repository_triggers_now_collapse(self) -> None:
        """ADR-052's founding case, answered the other way round — deliberately.

        Adding 26 repositories fired 26 whole-project analyses, and ADR-052 called every one of
        them honest: the queue could not tell what a request asked for, so refusing any of them
        risked dropping work. It can tell now. The first one runs, the second waits, and the
        remaining 24 are covered by the one waiting — which, by late resolve, will read the
        project with all 26 repositories present. Two analyses, same answer, 24 fewer runs.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                # job-1 must have LEFT `_pending` before the rest arrive, or it would be the
                # covering request and the queue would run one analysis, not two.
                await _wait_for(lambda: ("job-1", "running", "") in _job_writes)
                for i in range(2, 27):
                    await handle.signal(AnalysisQueueWorkflow.enqueue, _spec(f"job-{i}"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert [e for e in _events if e.startswith("start:")] == ["start:job-1", "start:job-2"]
        covered = [w for w in _job_writes if w[1] == "cancelled"]
        assert len(covered) == 24, covered
        assert all(w[2] == "covered by queued job job-2" for w in covered), covered

    async def test_a_running_analysis_covers_nothing(self) -> None:
        """It read the project BEFORE the new request existed, so it cannot answer it."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: "start:job-1" in _events)
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-2"))
                await _wait_for(lambda: "end:job-2" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert not [w for w in _job_writes if w[1] == "cancelled"], _job_writes

    async def test_only_waiting_main_polls_cover_later_polls(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True
                for job, sha in (("running", "a" * 40), ("waiting", "b" * 40), ("later", "c" * 40)):
                    await handle.signal(AnalysisQueueWorkflow.enqueue, AnalysisRequestSpec(
                        project_id=PROJECT, job_id=job, request_key=f"poll-{sha[:8]}",
                        mode="hot", commit_sha=sha,
                    ))
                    if job == "running":
                        await _wait_for(lambda: ("running", "running", "") in _job_writes)
                await handle.signal(AnalysisQueueWorkflow.enqueue, AnalysisRequestSpec(
                    project_id=PROJECT, job_id="explicit", request_key="manual",
                    mode="hot", commit_sha="d" * 40,
                ))
                await _wait_for(lambda: "end:explicit" in _events)
                await _wait_for_key_release(handle, "explicit")
                history = await handle.fetch_history()
            finally:
                await _teardown(handle, worker_task)

        await Replayer(workflows=[AnalysisQueueWorkflow]).replay_workflow(history)
        assert ("later", "cancelled", "covered by queued job waiting") in _job_writes
        assert [e for e in _events if e.startswith("start:")] == [
            "start:running", "start:waiting", "start:explicit",
        ]

    async def test_edit_notifications_coalesce_behind_a_running_hot_refresh(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True
                for job_id in ("running", "waiting", "covered"):
                    await handle.signal(AnalysisQueueWorkflow.enqueue, AnalysisRequestSpec(
                        project_id=PROJECT, job_id=job_id, request_key=job_id, mode="hot",
                        requester_user_id="editor",
                    ))
                    if job_id == "running":
                        await _wait_for(lambda: ("running", "running", "") in _job_writes)
                await _wait_for(lambda: "end:waiting" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert ("covered", "cancelled", "covered by queued job waiting") in _job_writes
        assert [e for e in _events if e.startswith("start:")] == ["start:running", "start:waiting"]

    async def test_an_incremental_request_is_neither_covered_nor_covering(self) -> None:
        """`changed_files` names work the whole-project run does not do in the same way — the
        incremental pipeline (L4-L10 over those files) is a different request, not a subset."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: ("job-1", "running", "") in _job_writes)
                incremental = AnalysisRequestSpec(
                    project_id=PROJECT, job_id="job-2", request_key="job-2",
                    changed_files=["a.py"],
                )
                await handle.signal(AnalysisQueueWorkflow.enqueue, incremental)
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-3"))
                await _wait_for(lambda: "end:job-3" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert not [w for w in _job_writes if w[1] == "cancelled"], _job_writes
        assert [e for e in _events if e.startswith("start:")] == [
            "start:job-1", "start:job-2", "start:job-3",
        ]

    async def test_a_request_naming_layers_is_not_covered(self) -> None:
        """A subset run is a different question from the whole project.

        This is a REAL shape, not a hypothetical: `servicer.start_analysis` passes whatever
        `layers` the caller named, so MCP and the UI can ask for L4-L10 alone. Written because
        mutation Q2 — `_is_whole_project` reduced to `mode == "full"` — left every test in this
        class green except the incremental one, so neither the `layers` clause nor the
        `commit_sha` clause below was distinguished by anything.
        """
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: ("job-1", "running", "") in _job_writes)
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-2"))
                subset = AnalysisRequestSpec(
                    project_id=PROJECT, job_id="job-3", request_key="job-3",
                    layers=["L4", "L9"],
                )
                await handle.signal(AnalysisQueueWorkflow.enqueue, subset)
                await _wait_for(lambda: "end:job-3" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert not [w for w in _job_writes if w[1] == "cancelled"], _job_writes

    async def test_a_request_pinned_to_a_commit_is_not_covered(self) -> None:
        """The poll sweep asks for a named head (`mode=hot`, `commit_sha`); a full run resolves
        to whatever is newest, which is a different question."""
        async with await WorkflowEnvironment.start_time_skipping() as env:
            handle, worker_task = await _start(env)
            try:
                _stall_running_mark[0] = True
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-1"))
                await _wait_for(lambda: ("job-1", "running", "") in _job_writes)
                await handle.signal(AnalysisQueueWorkflow.enqueue, _spec("job-2"))
                pinned = AnalysisRequestSpec(
                    project_id=PROJECT, job_id="job-3", request_key="poll-abc12345",
                    mode="hot", commit_sha="abc12345",
                )
                await handle.signal(AnalysisQueueWorkflow.enqueue, pinned)
                # The poll sweep's shape carries BOTH `mode="hot"` and a sha, so it would be
                # excluded by the mode alone and says nothing about the sha. This second cell
                # is the one that reads the `commit_sha` clause: no producer builds it today,
                # and the clause is deliberate rather than dead — a full run that names a head
                # is asking for THAT head, and the waiting one will resolve to whatever is
                # newest when it drains.
                pinned_full = AnalysisRequestSpec(
                    project_id=PROJECT, job_id="job-4", request_key="job-4",
                    commit_sha="def67890",
                )
                await handle.signal(AnalysisQueueWorkflow.enqueue, pinned_full)
                await _wait_for(lambda: "end:job-4" in _events)
            finally:
                await _teardown(handle, worker_task)

        assert not [w for w in _job_writes if w[1] == "cancelled"], _job_writes
