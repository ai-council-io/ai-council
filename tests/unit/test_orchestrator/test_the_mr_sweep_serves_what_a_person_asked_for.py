"""The MR sweep serves the review requests people left (ADR-184).

Measured on keycloak 2026-09-29: Review on !53279 was refused (the line was not analysed), the
page ran the branch pass, the person moved on — and the pass built the line three minutes later
with nobody left to ask. review-service now keeps such a press as the person's request, and each
tick of this sweep asks about the oldest page of them again. Pinned here on a time-skipping
Temporal environment, with fakes registered under the REAL activities' names:

* every outcome a request can have is written down — a run closes it, a refusal waiting repairs
  keeps it open, any other refusal closes it with review-service's sentence, a day of waiting
  expires it WITHOUT asking;
* each listed request lands in exactly one count, derived from the output's own
  `per_request_bucket` marks;
* the first failure of review-service or of our own store ends the pass over requests, and what
  it did not reach is counted, not dropped;
* at ten times the page (`REVIEW_REQUESTS_PER_TICK`), one tick asks about exactly one page,
  oldest first, and names the rest as deferred.

What each activity puts on the wire is pinned at the bottom, on the proto messages.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import fields
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.review.v1 import (
    ReviewNotStarted,
    ReviewRunHandle,
    ReviewRunState,
)
from ai_council_proto.ai_council.state.v1 import (
    ListOpenReviewRequestsResponse,
    ReviewRequest,
    ReviewRequestClosure,
    SettleReviewRequestResponse,
)
from orchestrator_service.activities import mr_review_sweep as acts
from orchestrator_service.workflows.mr_review_sweep import (
    PER_REQUEST_BUCKET,
    REVIEW_REQUEST_TTL,
    REVIEW_REQUESTS_PER_TICK,
    MrReviewSweepInput,
    MrReviewSweepOutput,
    MrReviewSweepWorkflow,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-mr-sweep-requests"
_MODULE = "orchestrator_service.activities.mr_review_sweep"


def _name(fn: object) -> str:
    """The name the workflow actually asks for, taken from the activity."""
    return getattr(fn, "__temporal_activity_definition").name  # noqa: B009


_world: dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _fresh_world() -> None:
    _world.clear()
    _world.update(
        requests=[], open_total=None, list_failure=False, limits=[],
        dispatch={}, dispatch_failure=set(), dispatched=[],
        settle_failure=set(), settled=[],
    )


@activity.defn(name=_name(acts.list_projects_for_mr_watch))
async def fake_list_projects() -> list[acts.WatchedProjectToSweep]:
    return []


@activity.defn(name=_name(acts.list_mr_review_watermarks))
async def fake_watermarks(project_id: str) -> list[acts.MrWatermark]:
    del project_id
    return []


@activity.defn(name=_name(acts.list_open_mrs_for_repo))
async def fake_open_mrs(owner_id: str, repo: acts.RepoToSweep) -> acts.OpenMrsResult:
    del owner_id
    return acts.OpenMrsResult(repo_id=repo.repo_id)


@activity.defn(name=_name(acts.dispatch_mr_review))
async def fake_dispatch(
    project_id: str, repo_id: str, branch: str, head_sha: str,
) -> acts.DispatchResult:
    _world["dispatched"].append((project_id, repo_id, branch, head_sha))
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
    del record
    return True


@activity.defn(name=_name(acts.list_open_review_requests))
async def fake_list_requests(limit: int) -> acts.OpenReviewRequestsPage:
    _world["limits"].append(limit)
    if _world["list_failure"]:
        raise ApplicationError("state-service refused the listing", non_retryable=True)
    oldest_first = sorted(_world["requests"], key=lambda r: r.requested_at)
    total = _world["open_total"]
    return acts.OpenReviewRequestsPage(
        requests=oldest_first[:limit],
        open_total=len(oldest_first) if total is None else total,
    )


@activity.defn(name=_name(acts.settle_review_request))
async def fake_settle(settlement: acts.RequestSettlement) -> bool:
    if settlement.branch in _world["settle_failure"]:
        raise ApplicationError("state-service is unreachable", non_retryable=True)
    _world["settled"].append(settlement)
    return True


_ALL_FAKES = [
    fake_list_projects, fake_watermarks, fake_open_mrs, fake_dispatch, fake_stamp,
    fake_record, fake_list_requests, fake_settle,
]


async def _run() -> MrReviewSweepOutput:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE, workflows=[MrReviewSweepWorkflow],
            activities=_ALL_FAKES,
        )
        task = asyncio.create_task(_serve(worker))
        try:
            return await env.client.execute_workflow(
                MrReviewSweepWorkflow.run, MrReviewSweepInput(),
                id="test-mr-sweep-requests-run", task_queue=QUEUE,
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _request(branch: str, *, age: float = 60, project: str = "p1") -> acts.ReviewRequestToServe:
    return acts.ReviewRequestToServe(
        project_id=project, repo_id="r1", branch=branch, requested_by="user-1",
        requested_at=int(time.time() - age), attempts=0,
    )


def _buckets(out: MrReviewSweepOutput) -> dict[str, int]:
    return {
        f.name: getattr(out, f.name) for f in fields(out) if f.metadata.get(PER_REQUEST_BUCKET)
    }


def _settled(branch: str) -> acts.RequestSettlement:
    [found] = [s for s in _world["settled"] if s.branch == branch]
    return found


@pytest.mark.asyncio
class TestEveryOutcomeIsWrittenDown:
    async def test_each_request_is_served_and_settled_as_what_became_of_it(self) -> None:
        _world["requests"] = [
            _request("pull/1", age=500),                               # a run starts
            _request("pull/2", age=400),                               # waiting repairs it
            _request("main", age=300),                                 # the base line
            _request("pull/4", age=REVIEW_REQUEST_TTL.total_seconds() + 60),  # a day passed
        ]
        _world["dispatch"] = {
            "pull/2": acts.DispatchResult(
                refused="its analysis has been ordered", awaiting_analysis=True,
                not_started="LINE_NOT_ANALYSED",
            ),
            "main": acts.DispatchResult(
                refused="this line is the base of its repository", not_started="LINE_IS_BASE",
            ),
        }

        out = await _run()

        dispatched = _settled("pull/1")
        assert (dispatched.close_as, dispatched.run_id) == (acts.REQUEST_DISPATCHED, "run-pull/1")
        waiting = _settled("pull/2")
        assert waiting.close_as == acts.REQUEST_KEPT_OPEN
        assert (waiting.last_answer, waiting.last_reason) == (
            "LINE_NOT_ANALYSED", "its analysis has been ordered",
        )
        refused = _settled("main")
        assert refused.close_as == acts.REQUEST_REFUSED
        assert refused.last_reason == "this line is the base of its repository"
        assert out.request_causes == ["p1/r1@main: this line is the base of its repository"]
        expired = _settled("pull/4")
        assert expired.close_as == acts.REQUEST_EXPIRED
        assert "pull/4" not in [d[2] for d in _world["dispatched"]], (
            "a request a day old is closed without asking — a review started now answers a "
            "press nobody is waiting on"
        )
        assert out.review_requests_stopped == ""

    async def test_a_person_asked_for_the_line_so_no_head_is_sent(self) -> None:
        _world["requests"] = [_request("pull/53279")]

        await _run()

        assert _world["dispatched"] == [("p1", "r1", "pull/53279", "")]

    async def test_one_tick_writes_every_attempt_under_one_key(self) -> None:
        """The key a retried settle is counted once by: the tick's own clock, the same for
        every request of one tick, and never zero (zero is "whenever it arrives")."""
        _world["requests"] = [_request("pull/1"), _request("pull/2", age=30)]
        _world["dispatch"] = {"pull/1": acts.DispatchResult(
            refused="not analysed", not_started="LINE_NOT_ANALYSED",
        )}

        await _run()

        keys = {s.tried_at for s in _world["settled"]}
        assert len(keys) == 1 and next(iter(keys)) > 0


@pytest.mark.asyncio
class TestEachListedRequestLandsInOneCount:
    async def test_the_counts_add_up_to_the_page(self) -> None:
        _world["requests"] = [
            _request("pull/1", age=500), _request("pull/2", age=400),
            _request("main", age=300), _request("pull/4", age=90_000),
        ]
        _world["dispatch"] = {
            "pull/2": acts.DispatchResult(refused="wait", not_started="LINE_UNKNOWN"),
            "main": acts.DispatchResult(refused="base", not_started="LINE_IS_BASE"),
        }

        out = await _run()
        buckets = _buckets(out)

        assert set(buckets) >= {
            "requests_dispatched", "requests_waiting", "requests_refused", "requests_expired",
            "requests_dispatch_failed", "requests_not_reached",
        }, "the marks were lost: the identity below would check nothing"
        assert sum(buckets.values()) == out.review_requests_listed == 4
        assert [n for n, c in buckets.items() if c] == [
            "requests_dispatched", "requests_waiting", "requests_refused", "requests_expired",
        ]


@pytest.mark.asyncio
class TestTheFirstFailureEndsThePass:
    async def test_review_service_not_reached_keeps_the_request_and_stops(self) -> None:
        _world["requests"] = [
            _request("pull/1", age=300), _request("pull/2", age=200), _request("pull/3", age=100),
        ]
        _world["dispatch_failure"] = {"pull/1"}

        out = await _run()

        kept = _settled("pull/1")
        assert kept.close_as == acts.REQUEST_KEPT_OPEN
        assert kept.last_reason.startswith("review-service could not be asked:")
        assert [d[2] for d in _world["dispatched"]] == ["pull/1"], (
            "one unreachable review-service must not cost a dispatch allowance per request"
        )
        assert (out.requests_dispatch_failed, out.requests_not_reached) == (1, 2)
        assert "pull/1" in out.review_requests_stopped
        assert sum(_buckets(out).values()) == out.review_requests_listed

    async def test_our_own_store_failing_stops_the_pass_and_says_where(self) -> None:
        _world["requests"] = [
            _request("pull/1", age=300), _request("pull/2", age=200), _request("pull/3", age=100),
        ]
        _world["settle_failure"] = {"pull/2"}

        out = await _run()

        assert [d[2] for d in _world["dispatched"]] == ["pull/1", "pull/2"]
        assert out.requests_not_reached == 1
        assert "pull/2" in out.review_requests_stopped
        assert "could not be written down" in out.review_requests_stopped

    async def test_a_listing_that_failed_is_named_and_the_tick_ends_well(self) -> None:
        _world["list_failure"] = True

        out = await _run()

        assert out.review_requests_stopped.startswith(
            "The open review requests could not be read",
        )
        assert _world["dispatched"] == [] and out.review_requests_listed == 0


@pytest.mark.asyncio
class TestAFullPageDefersTheRest:
    async def test_ten_times_the_page_asks_about_one_page_oldest_first(self) -> None:
        """Ten times `REVIEW_REQUESTS_PER_TICK` open at once. What grows is the number of
        people who pressed Review on a line not analysed yet — one on the stand when this was
        written — and what bounds a tick is the page, whatever is waiting."""
        volume = 10 * REVIEW_REQUESTS_PER_TICK
        _world["requests"] = [
            _request(f"pull/{n}", age=volume - n + 60) for n in range(volume)
        ]

        out = await _run()

        assert _world["limits"] == [REVIEW_REQUESTS_PER_TICK]
        asked = [d[2] for d in _world["dispatched"]]
        assert asked == [f"pull/{n}" for n in range(REVIEW_REQUESTS_PER_TICK)], (
            "one page, and the requests that waited longest first"
        )
        assert out.review_requests_open == volume
        assert out.review_requests_deferred == volume - REVIEW_REQUESTS_PER_TICK
        assert out.requests_dispatched == REVIEW_REQUESTS_PER_TICK


# --- The activities: what reaches state-service and what comes back ------------------------


def _stub(method: str, response: object) -> tuple[Any, AsyncMock]:
    mock_stub = AsyncMock()
    getattr(mock_stub, method).return_value = response
    return patch(f"{_MODULE}.create_stub", return_value=(mock_stub, MagicMock())), mock_stub


@pytest.mark.asyncio
async def test_the_listing_asks_every_project_for_a_bounded_page() -> None:
    patcher, stub = _stub("list_open_review_requests", ListOpenReviewRequestsResponse(
        requests=[ReviewRequest(
            id="r", project_id="p1", repo_id="r1", branch="pull/7", requested_by="user-1",
            requested_at=1_790_000_000, attempts=2,
        )],
        open_total=9,
    ))
    with patcher:
        page = await acts.list_open_review_requests(50)

    sent = stub.list_open_review_requests.await_args.args[0]
    assert (sent.project_id, sent.limit) == ("", 50)
    assert page.open_total == 9
    assert page.requests == [acts.ReviewRequestToServe(
        project_id="p1", repo_id="r1", branch="pull/7", requested_by="user-1",
        requested_at=1_790_000_000, attempts=2,
    )]


@pytest.mark.asyncio
@pytest.mark.parametrize(("word", "closure"), [
    (acts.REQUEST_KEPT_OPEN, ReviewRequestClosure.UNSPECIFIED),
    (acts.REQUEST_DISPATCHED, ReviewRequestClosure.DISPATCHED),
    (acts.REQUEST_REFUSED, ReviewRequestClosure.REFUSED),
    (acts.REQUEST_EXPIRED, ReviewRequestClosure.EXPIRED),
])
async def test_a_settlement_reaches_state_service_with_its_key(
    word: str, closure: ReviewRequestClosure,
) -> None:
    patcher, stub = _stub("settle_review_request", SettleReviewRequestResponse(settled=True))
    with patcher:
        settled = await acts.settle_review_request(acts.RequestSettlement(
            project_id="p1", repo_id="r1", branch="pull/7", close_as=word, run_id="run-1",
            last_answer="LINE_NOT_ANALYSED", last_reason="ordered", tried_at=1_790_000_000,
        ))

    sent = stub.settle_review_request.await_args.args[0]
    assert sent.close_as == closure
    assert (sent.run_id, sent.last_answer, sent.last_reason, sent.tried_at) == (
        "run-1", "LINE_NOT_ANALYSED", "ordered", 1_790_000_000,
    )
    assert settled is True


@pytest.mark.asyncio
async def test_a_word_with_no_closure_fails_without_a_retry() -> None:
    with pytest.raises(ApplicationError) as caught:
        await acts.settle_review_request(acts.RequestSettlement(close_as="closed-ish"))

    assert caught.value.non_retryable


@pytest.mark.asyncio
@pytest.mark.parametrize(("value", "name"), [
    (ReviewNotStarted.LINE_NOT_ANALYSED, "LINE_NOT_ANALYSED"),
    (ReviewNotStarted.LINE_IS_BASE, "LINE_IS_BASE"),
    (987, "987"),
])
async def test_the_refusal_travels_by_name_and_an_unknown_one_by_number(
    value: int, name: str,
) -> None:
    """The request is kept or closed by this name; a value this build predates must not crash
    the dispatch — it is kept as its number and closed with review-service's own sentence."""
    patcher, _ = _stub("review_branch", ReviewRunHandle(
        run_id="", state=ReviewRunState.FAILED, unavailable_reason="refused",
        # The wire hands over a bare int for a value this build's enum lacks.
        not_started=cast(ReviewNotStarted, value),
    ))
    with patcher:
        result = await acts.dispatch_mr_review("p1", "r1", "pull/7")

    assert (result.refused, result.not_started) == ("refused", name)
