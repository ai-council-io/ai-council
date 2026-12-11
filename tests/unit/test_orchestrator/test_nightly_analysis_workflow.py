"""Tests for ``NightlyAnalysisSweepWorkflow`` (nightly full-analysis sweep).

Since ADR-052 the sweep no longer starts ``AnalyzeProjectWorkflow`` itself: it
creates the job row, then blocks on ``enqueue_and_await_analysis`` while the
project's ``AnalysisQueueWorkflow`` runs the analysis. Blocking is what keeps
the sweep's GLOBAL cap of ``_MAX_CONCURRENT_ANALYSES`` projects — a per-project
queue cannot bound concurrency across projects, and those concurrent analyses
often mint the same forge user's credential.

The input-construction contract (FULL mode, local vs forge branching, clone
identity) moved to ``resolve_analyze_input`` and is pinned by
``test_resolve_analyze_input.py``; the sweep now only decides WHICH projects run
and how many at once.

Both layers here are deterministic: activity fakes record what the sweep asked
for, and the sweep's counters reflect real terminal outcomes.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from orchestrator_service.activities.project_poll import ProjectToAnalyze
from orchestrator_service.analysis_request import AnalysisRequestSpec
from orchestrator_service.workflows.nightly_analysis import (
    _MAX_CONCURRENT_ANALYSES,
    NightlyAnalysisSweepInput,
    NightlyAnalysisSweepOutput,
    NightlyAnalysisSweepWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-nightly-analysis"


# ---------------------------------------------------------------------------
# Capture-style fakes. Activities run OUTSIDE the workflow sandbox, so they may
# record what happened into module state.
# ---------------------------------------------------------------------------


_list_result: list[ProjectToAnalyze] = []
_enqueued: list[AnalysisRequestSpec] = []
# Concurrency probe: how many analyses were in flight at the same moment.
_in_flight: list[int] = [0]
_max_in_flight: list[int] = [0]


@activity.defn(name="list_all_projects_for_analysis")
async def fake_list() -> list[ProjectToAnalyze]:
    return list(_list_result)


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return f"job-{project_id}"


@activity.defn(name="enqueue_and_await_analysis")
async def fake_enqueue_and_await(spec: AnalysisRequestSpec) -> str:
    _enqueued.append(spec)
    _in_flight[0] += 1
    _max_in_flight[0] = max(_max_in_flight[0], _in_flight[0])
    try:
        # Hold the slot long enough for the semaphore's width to be observable.
        await asyncio.sleep(0.05)
        if spec.project_id.startswith("fail"):
            return "failed"
        if spec.project_id.startswith("cancel"):
            return "cancelled"
        return "completed"
    finally:
        _in_flight[0] -= 1


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _list_result.clear()
    _enqueued.clear()
    _in_flight[0] = 0
    _max_in_flight[0] = 0


async def _run(env: WorkflowEnvironment) -> NightlyAnalysisSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[NightlyAnalysisSweepWorkflow],
        activities=[fake_list, fake_create_job, fake_enqueue_and_await],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            NightlyAnalysisSweepWorkflow.run,
            NightlyAnalysisSweepInput(),
            id="test-nightly-analysis-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _forge(
    project_id: str,
    *,
    last_polled_sha: str = "sha-1",
    company_id: str = "co-1",
) -> ProjectToAnalyze:
    return ProjectToAnalyze(
        project_id=project_id,
        provider="github",
        path="",
        languages=[],
        canonical_url=f"https://github.com/acme/{project_id}.git",
        default_branch="main",
        owner_id="u-1",
        provider_project_id=f"{project_id}/repo",
        last_polled_sha=last_polled_sha,
        company_id=company_id,
    )


def _local(
    project_id: str,
    *,
    path: str = "/projects/p",
    languages: list[str] | None = None,
) -> ProjectToAnalyze:
    return ProjectToAnalyze(
        project_id=project_id,
        provider="local",
        path=path,
        languages=languages if languages is not None else ["python"],
        canonical_url=f"local://{project_id}",
        default_branch="main",
        owner_id="",
        provider_project_id="",
        last_polled_sha="",
        company_id="co-1",
    )


@pytest.mark.asyncio
class TestSweepEnqueues:
    async def test_requests_a_full_analysis_per_project(self) -> None:
        _list_result.extend([_forge("p-1"), _local("p-2")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.analyses_completed == 2
        assert {s.project_id for s in _enqueued} == {"p-1", "p-2"}
        assert {s.mode for s in _enqueued} == {"full"}
        # The job row is created before the enqueue, so an activity retry
        # re-attaches to the same analysis instead of starting a second one.
        assert {s.job_id for s in _enqueued} == {"job-p-1", "job-p-2"}

    async def test_request_key_dedups_a_same_day_refire(self) -> None:
        """Stable key: re-running today's sweep must not double-analyse."""
        _list_result.append(_forge("p-1"))
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env)

        assert len(_enqueued) == 1
        key = _enqueued[0].request_key
        assert key.startswith("nightly-")
        # Date-shaped suffix, so tomorrow's sweep gets a different key.
        assert len(key) == len("nightly-") + 8


@pytest.mark.asyncio
class TestSweepDrain:
    async def test_empty_project_list_is_noop(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.projects_considered == 0
        assert out.analyses_completed == 0
        assert out.failed_project_ids == []

    async def test_single_project_completes(self) -> None:
        _list_result.append(_forge("p-1"))
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.projects_considered == 1
        assert out.analyses_completed == 1
        assert out.failed_project_ids == []

    async def test_more_projects_than_pool_width_all_drain(self) -> None:
        _list_result.extend(
            [_forge("p-1"), _forge("p-2"), _local("p-3"), _forge("p-4"), _local("p-5")],
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.projects_considered == 5
        assert out.analyses_completed == 5
        assert out.failed_project_ids == []

    async def test_global_concurrency_cap_is_preserved(self) -> None:
        """The blocking activity must hold the semaphore slot for the analysis.

        Without this, the sweep would enqueue every project at once and a
        hundred projects would clone (and mint forge tokens) simultaneously.
        """
        _list_result.extend([_forge(f"p-{i}") for i in range(8)])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.analyses_completed == 8
        assert _max_in_flight[0] <= _MAX_CONCURRENT_ANALYSES
        # And it really did run several at once — not accidentally serial.
        assert _max_in_flight[0] > 1

    async def test_mixed_local_and_forge_both_run(self) -> None:
        _list_result.extend([_forge("forge-1"), _local("local-1")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.analyses_completed == 2
        assert out.failed_project_ids == []


@pytest.mark.asyncio
class TestErrorIsolation:
    async def test_one_failing_project_does_not_abort_the_sweep(self) -> None:
        _list_result.extend([_forge("p-ok-1"), _forge("fail-1"), _local("p-ok-2")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.projects_considered == 3
        assert out.analyses_completed == 2
        assert out.failed_project_ids == ["fail-1"]

    async def test_the_sweep_states_its_own_outcome(self, caplog) -> None:  # noqa: ANN001
        """A sweep that finishes ``Completed`` with failures inside must say so.

        Per-project failures were already logged where they happen, but a run over 27 projects
        scatters them through an hour of unrelated lines, and the workflow's terminal status
        reads ``Completed`` whether none failed or a third did. One project failed two nights
        running before anyone noticed; the only durable record was ``failed_project_ids``
        inside a result nobody reads (found by sessions f2 and 0d).

        Asserted on the summary line rather than on the returned object, because the object is
        exactly what went unread.
        """
        _list_result.extend([_forge("p-ok-1"), _forge("fail-1")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            with caplog.at_level("WARNING"):
                await _run(env)

        said = " ".join(r.getMessage() for r in caplog.records)
        assert "fail-1" in said, f"the failing project was not named; log said: {said!r}"
        assert "of 2" in said, "the count needs its denominator to mean anything"

    async def test_a_clean_sweep_does_not_warn(self, caplog) -> None:  # noqa: ANN001
        """Otherwise the summary becomes background and the one night that matters is lost.

        This is the same trade the knowledge rebind got wrong: once a healthy run warns every
        time, the run that should have warned says nothing new.
        """
        _list_result.extend([_forge("p-ok-1"), _local("p-ok-2")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            with caplog.at_level("WARNING"):
                await _run(env)

        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert not any("Nightly analysis finished" in w for w in warnings), (
            f"a clean sweep warned: {warnings}"
        )

    async def test_failed_outcome_is_recorded_not_raised(self) -> None:
        """The activity returns 'failed' rather than raising — raising would
        make Temporal retry it and analyse the project a second time."""
        _list_result.append(_forge("fail-only"))
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.analyses_completed == 0
        assert out.failed_project_ids == ["fail-only"]

    async def test_cancelled_analysis_counts_as_neither(self) -> None:
        _list_result.extend([_forge("cancel-1"), _forge("p-ok")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.analyses_completed == 1
        assert out.failed_project_ids == []


@pytest.mark.asyncio
class TestAPausedProject:
    """A project whose scheduled analysis is off is not analysed, and the sweep says so
    (``settings.scheduled_analysis.enabled``, owner decision 2026-10-28)."""

    async def test_it_is_not_analysed_and_is_named(self) -> None:
        frozen = _local("frozen-1")
        frozen.scheduled_analysis = False
        _list_result.extend([frozen, _local("p-ok")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert [s.project_id for s in _enqueued] == ["p-ok"]
        assert out.paused_project_ids == ["frozen-1"]
        assert out.projects_considered == 2
        assert out.analyses_completed == 1
        assert out.failed_project_ids == []

    async def test_the_summary_names_it_beside_the_count(self, caplog) -> None:  # noqa: ANN001
        """A project nobody analysed must not read as a quiet success: "1 of 2 completed" with no
        reason is the shape the outcome line exists to end."""
        frozen = _local("frozen-1")
        frozen.scheduled_analysis = False
        _list_result.extend([frozen, _local("p-ok")])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            with caplog.at_level("INFO"):
                await _run(env)
        said = " ".join(r.getMessage() for r in caplog.records if "Nightly analysis finished" in r.getMessage())
        assert "1 paused" in said and "frozen-1" in said, said
