"""Tests for ``ProjectMainPollSweepWorkflow`` (T1.8.b, ADR-024).

Activities are replaced with capture-style fakes so we can assert the sweep's
branching logic without any real gRPC calls.

Since ADR-052 the sweep no longer starts ``AnalyzeProjectWorkflow`` as a child:
it creates the job row and hands an ``AnalysisRequestSpec`` to the project's
queue through the ``enqueue_analysis`` activity. That makes the sweep easier to
observe — the requested mode and pinned head are visible directly on the
captured spec, instead of having to be relayed out of the workflow sandbox.

The sweep's behaviour is observed through activity-side side channels:

* ``_watermark_calls`` — the exact ``(project_id, sha)`` pairs written.
* ``_enqueued`` — the specs handed to the queue (mode, commit_sha, request_key).
* ``out.analyses_triggered`` / ``out.watermarks_advanced`` /
  ``out.failed_project_ids`` — sweep-level aggregate counters.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta

import pytest
from orchestrator_service.activities import analysis_queue as queue_activities
from orchestrator_service.activities.project_poll import (
    ForgeProjectToPoll,
    PollResult,
    RepoToPoll,
)
from orchestrator_service.activities.resolve_analyze_input import ResolvedAnalyzeInput
from orchestrator_service.analysis_request import (
    AnalysisRequestSpec,
    AnalyzeProjectInput,
    analysis_child_workflow_id,
    queue_workflow_id,
)
from orchestrator_service.workflows.analysis_queue import AnalysisQueueWorkflow
from orchestrator_service.workflows.analyze_project import AnalyzeProjectOutput
from orchestrator_service.workflows.project_main_poll import (
    ProjectMainPollSweepInput,
    ProjectMainPollSweepOutput,
    ProjectMainPollSweepWorkflow,
)
from temporalio import activity, workflow
from temporalio.client import WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.waiting import wait_until_awaited

QUEUE = "test-project-main-poll"


# ---------------------------------------------------------------------------
# Capture-style fakes for each activity + the child analysis workflow.
# ---------------------------------------------------------------------------


_list_result: list[ForgeProjectToPoll] = []
_poll_map: dict[str, PollResult] = {}
_watermark_calls: list[tuple[str, str]] = []
_repo_watermark_calls: list[tuple[str, str]] = []
_watermark_updated: dict[str, bool] = {}
# Repositories the sweep asked the forge about, in order.
_polled: list[str] = []
# Specs handed to the project's analysis queue. Proves the push-poll requests
# the HOT pipeline (ADR-027 / T11.2) against the head it observed.
_enqueued: list[AnalysisRequestSpec] = []


@activity.defn(name="list_forge_projects_for_poll")
async def fake_list() -> list[ForgeProjectToPoll]:
    return list(_list_result)


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return f"job-{project_id}"


@activity.defn(name="enqueue_analysis")
async def fake_enqueue(spec: AnalysisRequestSpec) -> None:
    _enqueued.append(spec)


@activity.defn(name="read_main_poll_retry_sha")
async def no_failed_poll(project_id: str) -> str:
    return ""


@activity.defn(name="poll_repository_commits")
async def fake_poll_repo(
    owner_id: str, project_id: str, repo: RepoToPoll,
) -> PollResult:
    _polled.append(repo.repository_id)
    # Keyed by repository_id so tests can vary outcomes per repo.
    return _poll_map.get(
        repo.repository_id, PollResult(project_id=project_id),
    )


@activity.defn(name="set_repository_watermark")
async def fake_repo_watermark(repository_id: str, sha: str) -> bool:
    _repo_watermark_calls.append((repository_id, sha))
    return _watermark_updated.get(repository_id, True)


@activity.defn(name="set_project_watermark")
async def fake_watermark(project_id: str, sha: str) -> bool:
    _watermark_calls.append((project_id, sha))
    return _watermark_updated.get(project_id, True)


@pytest.fixture(autouse=True)
def _reset_fakes() -> None:
    _list_result.clear()
    _poll_map.clear()
    _watermark_calls.clear()
    _repo_watermark_calls.clear()
    _watermark_updated.clear()
    _polled.clear()
    _enqueued.clear()


async def _run(env: WorkflowEnvironment) -> ProjectMainPollSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[ProjectMainPollSweepWorkflow],
        activities=[
            fake_list, fake_poll_repo, fake_repo_watermark, fake_watermark,
            fake_create_job, fake_enqueue, no_failed_poll,
        ],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            ProjectMainPollSweepWorkflow.run,
            ProjectMainPollSweepInput(),
            id="test-project-poll-sweep",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _project(
    project_id: str,
    last_polled_sha: str = "",
    provider: str = "github",
) -> ForgeProjectToPoll:
    return ForgeProjectToPoll(
        project_id=project_id,
        owner_id="u-1",
        provider=provider,
        provider_project_id=f"{project_id}/repo",
        default_branch="main",
        last_polled_sha=last_polled_sha,
        repos_to_poll=[RepoToPoll(
            repository_id=f"{project_id}-r1",
            name="repo",
            provider=provider,
            provider_repo_id=f"{project_id}/repo",
            branch="main",
            last_polled_sha=last_polled_sha,
            is_first=True,
        )],
    )


@workflow.defn(name="AnalyzeProjectWorkflow", sandboxed=False)
class PollAnalysis:
    @workflow.run
    async def run(self, inp: AnalyzeProjectInput) -> AnalyzeProjectOutput:
        return await workflow.execute_activity(
            "analyse_tip",
            inp,
            result_type=AnalyzeProjectOutput,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["exception", "failed", "cancelled"])
@pytest.mark.parametrize("coalesced", [False, True])
async def test_quiet_poll_retries_failed_analysis(
    monkeypatch: pytest.MonkeyPatch, outcome: str, coalesced: bool,
) -> None:
    project_id = "recovery"
    tip = "0" * 40
    blocker = asyncio.Event()
    initial_started = asyncio.Event()
    analysed: list[tuple[str, str]] = []
    job_statuses: dict[str, tuple[str, str]] = {}
    jobs = 0

    @activity.defn(name="list_forge_projects_for_poll")
    async def list_at_watermark() -> list[ForgeProjectToPoll]:
        sha = _repo_watermark_calls[-1][1] if _repo_watermark_calls else "0" * 40
        return [_project(project_id, sha)]

    @activity.defn(name="poll_repository_commits")
    async def poll_tip(owner_id: str, project_id: str, repo: RepoToPoll) -> PollResult:
        return PollResult(
            project_id=project_id,
            has_new_commits=tip != repo.last_polled_sha,
            new_head_sha=tip if tip != repo.last_polled_sha else "",
        )

    @activity.defn(name="create_analysis_job")
    async def create_job(project_id: str) -> str:
        nonlocal jobs
        jobs += 1
        return f"poll-job-{jobs}"

    @activity.defn(name="resolve_analyze_input")
    async def resolve(spec: AnalysisRequestSpec) -> ResolvedAnalyzeInput:
        return ResolvedAnalyzeInput(input=AnalyzeProjectInput(
            project_id=spec.project_id, repository_url="", job_id=spec.job_id, mode=spec.mode,
        ))

    @activity.defn(name="update_job_progress")
    async def mark(
        job_id: str, status: str, layer: str, progress: float, error: str, repo_heads: str,
    ) -> None:
        job_statuses[job_id] = (status, error)

    failing_job = "poll-job-2" if coalesced else "poll-job-1"

    @activity.defn
    async def analyse_tip(inp: AnalyzeProjectInput) -> AnalyzeProjectOutput:
        if inp.job_id == "poll-job-1":
            initial_started.set()
            await blocker.wait()
        if inp.job_id == failing_job:
            if outcome == "exception":
                raise ApplicationError("temporary clone error", non_retryable=True)
            if outcome == "failed":
                return AnalyzeProjectOutput(project_id, "failed", [], ["temporary clone error"])
        analysed.append((inp.job_id or "", tip))
        return AnalyzeProjectOutput(project_id, "completed", ["L1"], [])

    async with await WorkflowEnvironment.start_time_skipping() as env:
        monkeypatch.setattr(queue_activities, "_resolve_temporal_client", lambda: env.client)
        monkeypatch.setattr(queue_activities.settings, "task_queue", QUEUE)
        async with Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[ProjectMainPollSweepWorkflow, AnalysisQueueWorkflow, PollAnalysis],
            activities=[
                list_at_watermark, poll_tip, create_job, fake_repo_watermark, fake_watermark,
                queue_activities.enqueue_analysis, queue_activities.read_main_poll_retry_sha,
                resolve, mark, analyse_tip,
            ],
        ):
            async def sweep() -> ProjectMainPollSweepOutput:
                result = await env.client.execute_workflow(
                    ProjectMainPollSweepWorkflow.run, ProjectMainPollSweepInput(),
                    id="test-project-poll-sweep", task_queue=QUEUE,
                )
                assert result.failed_project_ids == []
                return result

            assert (await sweep()).analyses_triggered == 0  # no queue exists yet
            tip = "a" * 40
            assert (await sweep()).analyses_triggered == 1
            await asyncio.wait_for(initial_started.wait(), timeout=10)
            assert (await sweep()).analyses_triggered == 0  # active analysis
            queue = env.client.get_workflow_handle(queue_workflow_id(project_id))
            if coalesced:
                tip = "b" * 40
                assert (await sweep()).analyses_triggered == 1
                tip = "c" * 40
                assert (await sweep()).analyses_triggered == 1
                assert await queue.query(AnalysisQueueWorkflow.pending_keys) == ["poll-bbbbbbbb"]
            if outcome == "cancelled":
                if coalesced:
                    await queue.signal(AnalysisQueueWorkflow.cancel_request, failing_job)
                else:
                    child = env.client.get_workflow_handle(analysis_child_workflow_id(
                        project_id, failing_job,
                    ))
                    await child.cancel()
                    with pytest.raises(WorkflowFailureError):
                        await child.result()
            blocker.set()

            async def queue_idle() -> bool:
                return not await queue.query(AnalysisQueueWorkflow.active_job_ids)

            await wait_until_awaited(queue_idle, "the initial analyses reach terminal state")
            assert dict(_repo_watermark_calls)[f"{project_id}-r1"] == tip
            if coalesced:
                assert job_statuses["poll-job-3"] == (
                    "cancelled", "covered by queued job poll-job-2",
                )
            retry = await sweep()
            assert retry.projects_with_new_commits == 0
            assert retry.analyses_triggered == (0 if outcome == "cancelled" else 1)
            await wait_until_awaited(queue_idle, "the retry reaches terminal state")
            if outcome != "cancelled":
                assert analysed[-1] == (f"poll-job-{jobs}", tip)
            assert (await sweep()).analyses_triggered == 0
            history = await queue.fetch_history()

    await Replayer(workflows=[AnalysisQueueWorkflow]).replay_workflow(history)


@pytest.mark.asyncio
class TestEmptyProjectList:
    async def test_sweep_with_no_projects_is_noop(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)
        assert out.projects_considered == 0
        assert out.analyses_triggered == 0
        assert out.watermarks_advanced == 0
        assert _watermark_calls == []


@pytest.mark.asyncio
class TestBaseline:
    async def test_first_observation_advances_watermark_without_analysis(self) -> None:
        """T1.8 contract: first PollSince returns tip; record it, don't analyze."""
        _list_result.append(_project("p-new", last_polled_sha=""))
        _poll_map["p-new-r1"] = PollResult(
            project_id="p-new", new_head_sha="tip-sha", has_new_commits=True,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_considered == 1
        assert out.projects_with_new_commits == 1
        # Baseline bumps the watermark but does NOT trigger re-analysis —
        # ADR-027 says batch owns the initial indexing.
        assert out.analyses_triggered == 0
        assert out.watermarks_advanced == 1
        assert _repo_watermark_calls == [("p-new-r1", "tip-sha")]
        # Legacy transition mirror: first repo also stamps the project row.
        assert _watermark_calls == [("p-new", "tip-sha")]


@pytest.mark.asyncio
class TestSubsequentObservation:
    async def test_new_commits_trigger_child_analysis_and_advance_watermark(self) -> None:
        _list_result.append(_project("p-1", last_polled_sha="old-sha"))
        _poll_map["p-1-r1"] = PollResult(
            project_id="p-1", new_head_sha="new-sha", has_new_commits=True,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        # analyses_triggered is incremented AFTER the enqueue activity
        # resolves, so seeing 1 proves the analysis was handed to the queue.
        assert out.analyses_triggered == 1
        assert len(_enqueued) == 1
        spec = _enqueued[0]
        # ADR-027 / T11.2: the push-poll triggers the HOT pipeline, not full.
        assert spec.mode == "hot"
        # The observed head is pinned so the analysis runs against THAT commit.
        assert spec.commit_sha == "new-sha"
        assert spec.job_id == "job-p-1"
        # Stable key: re-observing the same head is the same trigger, so it
        # collapses in the queue (the old ``poll-reanalyze-<sha8>`` id did this).
        assert spec.request_key == "poll-new-sha"
        # Watermark advanced after trigger (ordering is deliberate so a
        # crash mid-sweep leaves the previous head in place for retry).
        assert out.watermarks_advanced == 1
        assert _repo_watermark_calls == [("p-1-r1", "new-sha")]
        assert _watermark_calls == [("p-1", "new-sha")]

    async def test_no_new_commits_leaves_state_untouched(self) -> None:
        _list_result.append(_project("p-quiet", last_polled_sha="x"))
        _poll_map["p-quiet-r1"] = PollResult(
            project_id="p-quiet", has_new_commits=False,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_with_new_commits == 0
        assert out.analyses_triggered == 0
        assert out.watermarks_advanced == 0
        assert _watermark_calls == []


@pytest.mark.asyncio
class TestRaceAndFailureIsolation:
    async def test_watermark_noop_logged_not_failed(self) -> None:
        """Project deleted between list and watermark write — benign race."""
        _list_result.append(_project("p-deleted", last_polled_sha="old"))
        _poll_map["p-deleted-r1"] = PollResult(
            project_id="p-deleted",
            new_head_sha="new",
            has_new_commits=True,
        )
        _watermark_updated["p-deleted-r1"] = False  # simulate NOT_FOUND benign

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        # Analysis still triggered — the sweep ordered trigger before
        # watermark deliberately, so a project mid-delete does NOT lose
        # the notification. The watermark counter stays at 0 because the
        # row is gone.
        assert out.analyses_triggered == 1
        assert out.watermarks_advanced == 0
        # Race does not get recorded as failure.
        assert out.failed_project_ids == []

    async def test_sweep_drains_remaining_projects_after_one_poll_empty(self) -> None:
        """One silent project cannot mask that the others still process."""
        _list_result.extend(
            [
                _project("p-silent", last_polled_sha="x"),
                _project("p-active", last_polled_sha="y"),
            ],
        )
        _poll_map["p-silent-r1"] = PollResult(
            project_id="p-silent", has_new_commits=False,
        )
        _poll_map["p-active-r1"] = PollResult(
            project_id="p-active",
            new_head_sha="new-sha",
            has_new_commits=True,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_considered == 2
        assert out.projects_with_new_commits == 1
        assert out.analyses_triggered == 1
        assert _watermark_calls == [("p-active", "new-sha")]


@pytest.mark.asyncio
class TestMultiRepoSweep:
    """ADR-046 (M3.1): per-repo polling with per-project trigger dedup."""

    async def test_two_moved_repos_trigger_one_analysis_two_watermarks(
        self,
    ) -> None:
        project = _project("p-multi", last_polled_sha="old")
        project.repos_to_poll = [
            RepoToPoll(
                repository_id="r-api", name="api", provider="gitlab",
                provider_repo_id="1", branch="main",
                last_polled_sha="old-a", is_first=True,
            ),
            RepoToPoll(
                repository_id="r-web", name="web", provider="gitlab",
                provider_repo_id="2", branch="main",
                last_polled_sha="old-b", is_first=False,
            ),
        ]
        _list_result.append(project)
        _poll_map["r-api"] = PollResult(
            project_id="p-multi", new_head_sha="sha-a", has_new_commits=True,
        )
        _poll_map["r-web"] = PollResult(
            project_id="p-multi", new_head_sha="sha-b", has_new_commits=True,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        # ONE analysis for the whole project (shared graph), not one per repo.
        assert out.analyses_triggered == 1
        assert [s.mode for s in _enqueued] == ["hot"]
        # Keyed on the FIRST moved repo's head.
        assert _enqueued[0].commit_sha == "sha-a"
        # BOTH repo watermarks advanced, after the trigger.
        assert out.watermarks_advanced == 2
        assert _repo_watermark_calls == [("r-api", "sha-a"), ("r-web", "sha-b")]
        # Legacy project mirror stamped only for the FIRST repo.
        assert _watermark_calls == [("p-multi", "sha-a")]

    async def test_moved_and_baseline_mix(self) -> None:
        project = _project("p-mix", last_polled_sha="old")
        project.repos_to_poll = [
            RepoToPoll(
                repository_id="r-old", name="old", provider="gitlab",
                provider_repo_id="1", branch="main",
                last_polled_sha="w", is_first=True,
            ),
            RepoToPoll(
                repository_id="r-fresh", name="fresh", provider="gitlab",
                provider_repo_id="2", branch="main",
                last_polled_sha="", is_first=False,
            ),
        ]
        _list_result.append(project)
        _poll_map["r-old"] = PollResult(
            project_id="p-mix", new_head_sha="adv", has_new_commits=True,
        )
        _poll_map["r-fresh"] = PollResult(
            project_id="p-mix", new_head_sha="tip", has_new_commits=True,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        # The moved repo triggers; the baseline repo only advances.
        assert out.analyses_triggered == 1
        assert out.watermarks_advanced == 2
        assert ("r-fresh", "tip") in _repo_watermark_calls
        assert ("r-old", "adv") in _repo_watermark_calls

    async def test_project_without_pollable_repos_skipped(self) -> None:
        project = _project("p-none", last_polled_sha="x")
        project.repos_to_poll = []
        _list_result.append(project)

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_with_new_commits == 0
        assert out.analyses_triggered == 0
        assert _repo_watermark_calls == []


@pytest.mark.asyncio
class TestAnUnreachableForgeIsNotAQuietBranch:
    """The sweep's own comment admitted the conflation; nothing acted on it.

    ``PollResult`` documents that an empty ``new_head_sha`` means "the branch is
    empty, the adapter shrugged (transient failure swallowed), or there are
    genuinely no new commits" — three facts in one value. ``_sweep_one`` then
    reads it as one::

        if not poll.has_new_commits or not poll.new_head_sha:
            continue

    So an owner whose forge token expired — GitLab rotates its refresh token on
    every use (ADR-024 §3), which is the ordinary way this happens — leaves the
    project counted in ``projects_considered``, absent from every other counter,
    and byte-identical to a project nobody pushed to. Pushes stop triggering
    re-analysis, permanently, and the sweep reports a clean run.

    This is `branch_sync_run`'s AF-255 one sweep over: "nothing to sweep" and
    "the pass failed" sharing a channel, where 196 of ~200 error rows turned out
    to be the first. The channel here already exists — ``failed_project_ids``
    says "poll or watermark write failed" — and the swallowing producer never
    reaches it, because it swallows and returns a NORMAL result.
    """

    async def test_a_swallowed_forge_failure_is_recorded_not_counted_as_quiet(
        self,
    ) -> None:
        _list_result.append(_project("p-dead-token", last_polled_sha="sha-old"))
        _poll_map["p-dead-token-r1"] = PollResult(
            project_id="p-dead-token",
            unreachable_reason="expired OAuth token",
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_considered == 1
        assert out.failed_project_ids == ["p-dead-token"], (
            "a project whose forge could not be reached is not a project with "
            "nothing new — it is one nobody could ask, and the sweep already "
            "has a channel that says so"
        )
        assert any("expired OAuth token" in line for line in out.poll_failures), (
            "the cause has to travel: 'this project failed' sends an operator "
            "looking, 'its owner's token expired' tells them who fixes it"
        )
        assert out.watermarks_advanced == 0, (
            "an unreachable forge must never move the watermark — that would "
            "skip the commits it could not read"
        )

    async def test_a_genuinely_quiet_project_stays_out_of_the_failure_channel(
        self,
    ) -> None:
        """The control, and the reason the assertion above is not vacuous.

        An implementation that reported EVERY project with no new commits as a
        failure would satisfy the test above and make the channel useless — the
        exact over-reporting that trains operators to ignore it.
        """
        _list_result.append(_project("p-quiet", last_polled_sha="sha-old"))
        _poll_map["p-quiet-r1"] = PollResult(project_id="p-quiet")

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_considered == 1
        assert out.failed_project_ids == []
        assert out.poll_failures == []

    async def test_one_unreachable_repo_does_not_stop_the_sweep(self) -> None:
        """Swallowing exists so one dead token cannot pause everyone else.

        Recording the failure must not undo that: the second project still gets
        polled, still triggers, and still advances.
        """
        _list_result.append(_project("p-dead", last_polled_sha="sha-old"))
        _list_result.append(_project("p-live", last_polled_sha="sha-old"))
        _poll_map["p-dead-r1"] = PollResult(
            project_id="p-dead", unreachable_reason="forge-service unreachable",
        )
        _poll_map["p-live-r1"] = PollResult(
            project_id="p-live", new_head_sha="sha-new", has_new_commits=True,
        )

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert out.projects_considered == 2
        assert out.failed_project_ids == ["p-dead"]
        assert out.analyses_triggered == 1
        assert _repo_watermark_calls == [("p-live-r1", "sha-new")]


@pytest.mark.asyncio
class TestAPausedProject:
    """A project whose scheduled analysis is off is not polled, and the sweep names it
    (``settings.scheduled_analysis.enabled``, ADR-222).

    The poll is the third scheduled pass beside the nightly analysis and the hourly branch sweep: a
    push it notices queues a hot analysis, and that analysis runs a branch pass of its own. Left out
    of the switch, it analysed four switched-off projects on 2026-10-29 because their upstreams moved.
    """

    async def test_it_is_not_polled_analysed_or_advanced_and_is_named(self) -> None:
        frozen = _project("p-frozen", last_polled_sha="sha-old")
        frozen.scheduled_analysis = False
        _list_result.extend([frozen, _project("p-live", last_polled_sha="sha-old")])
        # Both upstreams moved: only the switch can tell them apart.
        for pid in ("p-frozen", "p-live"):
            _poll_map[f"{pid}-r1"] = PollResult(project_id=pid, new_head_sha=f"{pid}-new", has_new_commits=True)

        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert _polled == ["p-live-r1"]
        assert [s.project_id for s in _enqueued] == ["p-live"]
        assert _repo_watermark_calls == [("p-live-r1", "p-live-new")]
        assert _watermark_calls == [("p-live", "p-live-new")]
        assert out.paused_project_ids == ["p-frozen"]
        assert out.projects_considered == 2
        assert out.analyses_triggered == 1
        assert out.failed_project_ids == []

    async def test_its_watermark_waits_so_switching_it_back_on_catches_up(self) -> None:
        """The paused sweep leaves the watermark where it was, so the first sweep after the switch
        goes back on sees everything that landed meanwhile as a move — one analysis, not silence."""
        frozen = _project("p-frozen", last_polled_sha="sha-old")
        frozen.scheduled_analysis = False
        _list_result.append(frozen)
        _poll_map["p-frozen-r1"] = PollResult(project_id="p-frozen", new_head_sha="sha-new", has_new_commits=True)
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env)
        assert _repo_watermark_calls == []

        frozen.scheduled_analysis = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env)

        assert [(s.project_id, s.commit_sha) for s in _enqueued] == [("p-frozen", "sha-new")]
        assert out.paused_project_ids == []
