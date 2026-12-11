"""`MrReviewSweepWorkflow` leaves each project's look behind for the review page (ADR-147).

The sweep's counts used to live only in the workflow's result, which no administrator
reads. Pinned here, on a time-skipping Temporal environment with fakes registered under
the REAL activities' names:

* every open merge request reaches the record under exactly the count it was filed in —
  derived from the output dataclass's own `per_mr_bucket` marks, never listed here;
* each repository reaches it as read / could not be read (with the cause) / no forge;
* a pass that stopped still leaves a record, naming the step in a person's words, and a
  repository it did not finish is left out whole, so its previous rows stand;
* a record that could not be written is counted, and the tick goes on.

What each activity puts on the wire is pinned on the proto messages below; what the rows
become is pinned against PostgreSQL in `tests/integration/test_the_mr_sweep_record_postgres.py`.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
from collections import Counter
from dataclasses import fields
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    MrSweepOutcome,
    MrSweepRepositoryState,
    RecordMrSweepResponse,
)
from orchestrator_service.activities import mr_review_sweep as acts
from orchestrator_service.workflows import mr_review_sweep as wf
from orchestrator_service.workflows.mr_review_sweep import (
    PER_MR_BUCKET,
    MrReviewSweepInput,
    MrReviewSweepOutput,
    MrReviewSweepWorkflow,
    pass_stopped_reason,
)
from temporalio import activity
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    RetryState,
    TimeoutError,
    TimeoutType,
)
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-mr-sweep-record"


def _name(fn: object) -> str:
    """The name the workflow actually asks for, taken from the activity."""
    return getattr(fn, "__temporal_activity_definition").name  # noqa: B009


_world: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _fresh_world() -> None:
    _world.clear()
    _world.update(
        projects=[], watermarks={}, open_mrs={}, dispatch={},
        watermark_failure=set(), dispatch_failure=set(), record_failure=set(),
        records=[],
    )


@activity.defn(name=_name(acts.list_projects_for_mr_watch))
async def fake_list_projects() -> list[acts.WatchedProjectToSweep]:
    return _world["projects"]


@activity.defn(name=_name(acts.list_mr_review_watermarks))
async def fake_watermarks(project_id: str) -> list[acts.MrWatermark]:
    if project_id in _world["watermark_failure"]:
        raise ApplicationError("state-service refused the read", non_retryable=True)
    return _world["watermarks"].get(project_id, [])


@activity.defn(name=_name(acts.list_open_mrs_for_repo))
async def fake_open_mrs(owner_id: str, repo: acts.RepoToSweep) -> acts.OpenMrsResult:
    del owner_id
    return _world["open_mrs"].get(repo.repo_id, acts.OpenMrsResult(repo_id=repo.repo_id))


@activity.defn(name=_name(acts.dispatch_mr_review))
async def fake_dispatch(
    project_id: str, repo_id: str, branch: str, head_sha: str,
) -> acts.DispatchResult:
    del project_id, repo_id, head_sha
    if branch in _world["dispatch_failure"]:
        raise ApplicationError("the review-service call never came back", non_retryable=True)
    return _world["dispatch"].get(branch, acts.DispatchResult(run_id="run-" + branch))


@activity.defn(name=_name(acts.stamp_mr_review_dispatched))
async def fake_stamp(
    project_id: str, repo_id: str, provider_mr_id: str,
    reviewed_head_sha: str, review_run_id: str,
) -> bool:
    del project_id, repo_id, provider_mr_id, reviewed_head_sha, review_run_id
    return True


@activity.defn(name=_name(acts.record_mr_sweep))
async def fake_record(record: acts.MrSweepRecord) -> bool:
    if record.project_id in _world["record_failure"]:
        raise ApplicationError("state-service is unreachable", non_retryable=True)
    _world["records"].append(record)
    return True


@activity.defn(name=_name(acts.list_open_review_requests))
async def fake_list_requests(limit: int) -> acts.OpenReviewRequestsPage:
    # Nobody left a review request in these ticks (ADR-184); registered so the tick takes
    # production's road rather than ending in "the requests could not be read".
    del limit
    return acts.OpenReviewRequestsPage()


@activity.defn(name=_name(acts.settle_review_request))
async def fake_settle(settlement: acts.RequestSettlement) -> bool:
    del settlement
    return True


async def _run() -> MrReviewSweepOutput:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE, workflows=[MrReviewSweepWorkflow],
            activities=[fake_list_projects, fake_watermarks, fake_open_mrs,
                        fake_dispatch, fake_stamp, fake_record,
                        fake_list_requests, fake_settle],
        )
        task = asyncio.create_task(_serve(worker))
        try:
            return await env.client.execute_workflow(
                MrReviewSweepWorkflow.run, MrReviewSweepInput(),
                id="test-mr-sweep-record-run", task_queue=QUEUE,
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _project(project_id: str, repos: dict[str, str]) -> acts.WatchedProjectToSweep:
    return acts.WatchedProjectToSweep(
        project_id=project_id, name=project_id, owner_id="u1", mr_watch_enabled_at=1_000,
        repositories=[
            acts.RepoToSweep(repo_id=r, provider=provider, provider_repo_id="9")
            for r, provider in repos.items()
        ],
    )


def _mr(mr_id: str, *, head: str = "h", created: int = 2_000) -> acts.OpenMr:
    return acts.OpenMr(
        provider_mr_id=mr_id, number=int(mr_id), source_branch=f"feat/{mr_id}",
        head_sha=head, created_at=created, title=f"Change {mr_id}",
        web_url=f"https://forge.test/mr/{mr_id}",
    )


def _every_outcome() -> None:
    """One project whose look reaches every outcome, a local and an unreadable repository."""
    _world["projects"] = [_project("p1", {"r1": "gitlab", "rl": "local", "r2": "gitlab"})]
    _world["watermarks"] = {"p1": [
        acts.MrWatermark(repo_id="r1", provider_mr_id="4", reviewed_head_sha="same"),
    ]}
    _world["open_mrs"] = {
        "r1": acts.OpenMrsResult(repo_id="r1", mrs=[
            _mr("1", created=500),         # opened before watching began
            _mr("2", head=""),             # the forge named no head
            _mr("3", head="new"),          # dispatched
            _mr("4", head="same"),         # already at the reviewed head
            _mr("5", head="broken"),       # the dispatch call broke
            _mr("6", head="refused"),      # the doer refused
            _mr("7", head="waiting"),      # waiting for its analysis
        ]),
        "r2": acts.OpenMrsResult(repo_id="r2", error="the forge answered 401"),
    }
    _world["dispatch"] = {
        "feat/5": acts.DispatchResult(error="review-service is unreachable"),
        "feat/6": acts.DispatchResult(refused="review is not wired here"),
        "feat/7": acts.DispatchResult(refused="not analysed; ordered", awaiting_analysis=True),
    }


def _buckets(out: MrReviewSweepOutput) -> dict[str, int]:
    return {f.name: getattr(out, f.name) for f in fields(out) if f.metadata.get(PER_MR_BUCKET)}


@pytest.mark.asyncio
async def test_every_merge_request_is_recorded_under_the_count_it_was_filed_in() -> None:
    """The page and the counts cannot tell two stories — checked on every count at once.

    The bucket set comes from the output dataclass; a count added later without feeding
    the record fails the per-bucket equality, and the non-vacuity control names any
    count this population no longer exercises.
    """
    _every_outcome()

    out = await _run()

    [record] = _world["records"]
    recorded = Counter(m.bucket for m in record.merge_requests)
    counted = _buckets(out)
    assert dict(recorded) == {name: n for name, n in counted.items() if n}, (
        f"the record says {dict(recorded)}, the counts say {counted}"
    )
    assert not [name for name, n in counted.items() if n == 0], (
        "this population no longer exercises every count, so the equality proves less"
    )
    assert record.failure == ""


@pytest.mark.asyncio
async def test_each_repository_is_recorded_as_what_the_look_could_do_with_it() -> None:
    _every_outcome()

    await _run()

    [record] = _world["records"]
    kinds = {r.repo_id: (r.kind, r.cause, r.open_mrs) for r in record.repositories}
    assert kinds == {
        "r1": (acts.REPO_READ, "", 7),
        "rl": (acts.REPO_NO_FORGE, "", 0),
        "r2": (acts.REPO_UNREADABLE, "the forge answered 401", 0),
    }
    # The merge requests of the unreadable repository are not invented: none reached it.
    assert {m.repo_id for m in record.merge_requests} == {"r1"}


@pytest.mark.asyncio
async def test_a_merge_request_carries_what_a_person_needs_to_find_it() -> None:
    _every_outcome()

    await _run()

    by_id = {m.provider_mr_id: m for m in _world["records"][0].merge_requests}
    assert (by_id["6"].bucket, by_id["6"].cause) == ("dispatch_refused", "review is not wired here")
    assert (by_id["7"].bucket, by_id["7"].cause) == ("mrs_awaiting_analysis", "not analysed; ordered")
    assert (by_id["5"].bucket, by_id["5"].cause) == ("dispatch_failures", "review-service is unreachable")
    assert by_id["3"].cause == ""
    assert (by_id["3"].title, by_id["3"].web_url, by_id["3"].opened_at) == (
        "Change 3", "https://forge.test/mr/3", 2_000,
    )


@pytest.mark.asyncio
async def test_a_pass_that_stopped_still_leaves_a_record_naming_the_step() -> None:
    """The failed project's record says what stopped it, and the next project is untouched."""
    _world["projects"] = [_project("p1", {"r1": "gitlab"}), _project("p2", {"r3": "gitlab"})]
    _world["watermark_failure"] = {"p1"}

    out = await _run()

    assert out.failed_project_ids == ["p1"]
    by_project = {r.project_id: r for r in _world["records"]}
    assert set(by_project) == {"p1", "p2"}
    stopped = by_project["p1"]
    assert "reading which heads were already reviewed" in stopped.failure
    assert "state-service refused the read" in stopped.failure
    assert "Activity task failed" not in stopped.failure
    assert stopped.repositories == [] and stopped.merge_requests == []
    assert by_project["p2"].failure == ""


@pytest.mark.asyncio
async def test_a_repository_the_pass_did_not_finish_is_left_out_whole() -> None:
    """Half a repository must not replace its whole previous list — nor sink the record.

    The discriminating input: merge requests of r1 were already filed when the pass
    stopped on a later one. Recorded without r1 itself, state-service would refuse them as
    rows of a repository the look did not read, and the refusal would take the failure
    sentence down with it. So the finished repository r0 is recorded, r1 is absent with
    all of its merge requests, and the failure names the step.
    """
    _world["projects"] = [_project("p1", {"r0": "gitlab", "r1": "gitlab"})]
    _world["open_mrs"] = {
        "r0": acts.OpenMrsResult(repo_id="r0", mrs=[_mr("10", head="a")]),
        "r1": acts.OpenMrsResult(repo_id="r1", mrs=[_mr("1", created=500), _mr("2", head="b")]),
    }
    _world["dispatch_failure"] = {"feat/2"}

    out = await _run()

    assert out.failed_project_ids == ["p1"]
    [record] = _world["records"]
    assert [r.repo_id for r in record.repositories] == ["r0"]
    assert {m.repo_id for m in record.merge_requests} == {"r0"}
    assert "asking review to review a merge request" in record.failure
    # The counts still say what happened before the stop: MR 1 was passed over, MR 10 sent.
    assert (out.mrs_before_watch_started, out.reviews_dispatched) == (1, 1)


@pytest.mark.asyncio
async def test_a_record_that_could_not_be_written_is_counted_and_the_tick_goes_on() -> None:
    _world["projects"] = [_project("p1", {"r1": "local"}), _project("p2", {"r2": "local"})]
    _world["record_failure"] = {"p1"}

    out = await _run()

    assert [r.project_id for r in _world["records"]] == ["p2"]
    assert len(out.records_not_written) == 1
    assert out.records_not_written[0].startswith("p1: ")
    assert "state-service is unreachable" in out.records_not_written[0]


@pytest.mark.asyncio
async def test_a_watched_project_with_no_repositories_is_a_finished_look() -> None:
    """Project state, not a failure — the channel split `branch_sync_run` paid for (AF-255)."""
    _world["projects"] = [_project("p1", {})]

    await _run()

    [record] = _world["records"]
    assert (record.failure, record.repositories, record.merge_requests) == ("", [], [])


# --- The words a person reads when a pass stopped -------------------------------------


def _activity_error(activity_type: str, cause: BaseException) -> ActivityError:
    err = ActivityError(
        "Activity task failed", scheduled_event_id=1, started_event_id=2, identity="w",
        activity_type=activity_type, activity_id="7", retry_state=RetryState.TIMEOUT,
    )
    err.__cause__ = cause
    return err


def test_a_timeout_is_said_as_time_and_the_step_as_what_it_was_doing() -> None:
    reason = pass_stopped_reason(_activity_error(
        "list_open_mrs_for_repo",
        TimeoutError("activity StartToClose timeout", type=TimeoutType.START_TO_CLOSE,
                     last_heartbeat_details=[]),
    ))

    assert reason == (
        "The pass over this project stopped while asking the forge for open merge "
        "requests: it did not finish in time."
    )
    assert "StartToClose" not in reason


def test_a_failure_carries_the_activitys_own_words() -> None:
    reason = pass_stopped_reason(_activity_error(
        "stamp_mr_review_dispatched", ApplicationError("the row was refused"),
    ))

    assert reason == (
        "The pass over this project stopped while recording a dispatched review: "
        "the row was refused"
    )


def test_a_failure_that_is_not_an_activitys_says_so_without_a_step() -> None:
    assert pass_stopped_reason(ValueError("bad state")) == (
        "The pass over this project stopped: bad state"
    )


# --- Gates: the vocabularies are held equal, both ways ---------------------------------


def test_every_count_has_an_outcome_and_every_outcome_a_count() -> None:
    buckets = {f.name for f in fields(MrReviewSweepOutput) if f.metadata.get(PER_MR_BUCKET)}
    outcomes = set(acts._OUTCOME_BY_BUCKET.values())  # noqa: SLF001

    assert set(acts._OUTCOME_BY_BUCKET) == buckets  # noqa: SLF001
    assert outcomes == {m for m in MrSweepOutcome if m != MrSweepOutcome.UNSPECIFIED}
    assert len(outcomes) == len(acts._OUTCOME_BY_BUCKET), "two counts share one outcome"  # noqa: SLF001


def test_every_repository_word_has_a_state_and_every_state_a_word() -> None:
    states = set(acts._STATE_BY_KIND.values())  # noqa: SLF001

    assert set(acts._STATE_BY_KIND) == {acts.REPO_READ, acts.REPO_UNREADABLE, acts.REPO_NO_FORGE}  # noqa: SLF001
    assert states == {m for m in MrSweepRepositoryState if m != MrSweepRepositoryState.UNSPECIFIED}


def test_every_step_of_a_projects_pass_has_words_for_the_page() -> None:
    """Derived from the workflow's own dispatches, so a new step is covered or named.

    Four dispatches are not steps of a project's pass, by position: the listing runs
    before any project, a failed record is counted in `records_not_written`, and the
    review requests (ADR-184) are read and settled after every project, their failures
    named in `review_requests_stopped`. `dispatch_mr_review` serves both, and it IS a
    step of a project's pass.
    """
    tree = ast.parse(inspect.getsource(wf))
    dispatched = {
        node.args[0].id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute_activity"
        and node.args and isinstance(node.args[0], ast.Name)
    }
    outside_a_pass = {
        "list_projects_for_mr_watch", "record_mr_sweep",
        "list_open_review_requests", "settle_review_request",
    }
    assert outside_a_pass <= dispatched  # the control
    steps = dispatched - outside_a_pass

    assert steps == set(wf._STEP_WORDS)  # noqa: SLF001


# --- The activity: the sweep's words become the record's vocabulary --------------------


@pytest.mark.asyncio
async def test_the_record_reaches_state_service_in_its_own_vocabulary() -> None:
    stub = AsyncMock()
    stub.record_mr_sweep.return_value = RecordMrSweepResponse(recorded=True)
    record = acts.MrSweepRecord(
        project_id="p1", failure="",
        repositories=[acts.SweptRepo(repo_id="r1", kind=acts.REPO_READ, open_mrs=3, capped=True)],
        merge_requests=[acts.SweptMr(repo_id="r1", provider_mr_id="9", number=9,
                                     bucket="mrs_awaiting_analysis", cause="ordered",
                                     opened_at=2_000, title="t", web_url="u")],
    )

    with patch.object(acts, "create_stub", return_value=(stub, MagicMock())), \
         patch.object(acts.settings, "mr_review_sweep_interval_seconds", 300):
        assert await acts.record_mr_sweep(record) is True

    [sent] = stub.record_mr_sweep.call_args.args
    assert (sent.project_id, sent.interval_seconds) == ("p1", 300)
    [repo] = sent.repositories
    assert (repo.state, repo.open_merge_requests, repo.capped) == (
        MrSweepRepositoryState.READ, 3, True,
    )
    [mr] = sent.merge_requests
    assert (mr.outcome, mr.cause, mr.opened_at, mr.title) == (
        MrSweepOutcome.AWAITING_ANALYSIS, "ordered", 2_000, "t",
    )


@pytest.mark.asyncio
async def test_a_word_with_no_translation_fails_without_a_retry() -> None:
    """A count added without its outcome is a code defect; a retry cannot fix it."""
    stub = AsyncMock()
    record = acts.MrSweepRecord(
        project_id="p1",
        merge_requests=[acts.SweptMr(repo_id="r1", provider_mr_id="9", bucket="mrs_invented")],
    )

    with patch.object(acts, "create_stub", return_value=(stub, MagicMock())), \
         pytest.raises(ApplicationError) as caught:
        await acts.record_mr_sweep(record)

    assert caught.value.non_retryable is True
    assert "mrs_invented" in str(caught.value)
    stub.record_mr_sweep.assert_not_awaited()
