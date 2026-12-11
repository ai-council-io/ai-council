"""A press of Review that cannot start a run yet is kept as the person's request (ADR-184).

Measured on keycloak 2026-09-29: Review on !53279 at 06:47:06 was refused (the line was not
analysed), the page ran the branch pass, and the person moved to another change at 06:47:40.
The pass built the line at 06:50:09 — and nobody ever asked for the review, because "run the
pass, then ask again" lived only in the tab that pressed. A reload lost even the fact that a run
was going: the run's id was held in React state and nowhere else.

So review-service keeps what the press asked for, where the MR sweep can serve it and the page
can read it back:

* a refusal that waiting or a pass repairs, from a PERSON (`requested_by`), is recorded as that
  person's request — with the refusal it got; the sweep's own asks record nothing;
* a refusal nothing repairs by waiting is not recorded — a request that can never be served;
* a run that starts for the line closes the line's open request, whoever started it;
* the page's press and the sweep's ask for one line are ONE run — `requested_by` stays out of
  the run's id, as `head_sha` does;
* `GetReviewState` says what is going on now: the run going for the line and the request;
* `ListReviewActivity` lists every line of a project with a run going or a request open.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewStateRequest,
    GetReviewStateResponse,
    ListReviewActivityRequest,
    ReviewActivity,
    ReviewNotStarted,
    ReviewRequestState,
)
from ai_council_proto.ai_council.state.v1 import ReviewRequest, ReviewRequestClosure
from ai_council_shared.review_requests import REPAIRED_BY_WAITING
from review_service.domain.state import never_reviewed
from review_service.graph_reader import LineIdentity
from review_service.review_requests import RequestRead
from review_service.run_registry import ReviewRunRegistry
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice
from .test_a_branch_review_measures_its_own_material import (
    _REVIEWER,
    _clean_judge,
    _Measurer,
    _Reader,
    _request,
    _Results,
    _Rules,
    _Runner,
    _Writer,
)
from .test_a_refusal_says_who_repairs_it import _Overlays

_ANALYSED = LineIdentity(incarnation="7", overlay_tip_sha="tip", overlay_base_sha="base")
_NOT_ANALYSED = LineIdentity(incarnation="7")
_UNKNOWN = LineIdentity(unknown_reason="Council's graph knows no branch 'feat/x'")


class _Requests:
    """Records what review-service asked of the request store, and answers what it is told."""

    def __init__(
        self, *, fail: str = "", read: RequestRead | None = None,
        open_ones: list[ReviewRequest] | None = None,
    ) -> None:
        self.recorded: list[dict[str, Any]] = []
        self.dispatched: list[dict[str, Any]] = []
        self._fail = fail
        self._read = read or RequestRead(request=None)
        self._open = open_ones or []

    async def record(self, **kwargs: Any) -> str:
        self.recorded.append(kwargs)
        return self._fail

    async def settle_dispatched(self, **kwargs: Any) -> str:
        self.dispatched.append(kwargs)
        return self._fail

    async def read(self, **kwargs: Any) -> RequestRead:
        return self._read

    async def list_open(self, **kwargs: Any) -> tuple[list[ReviewRequest], str]:
        return self._open, self._fail


class _StateReader(_Reader):
    """The branch road's reader, which can also answer a state read: nobody reviewed it."""

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> object:
        return never_reviewed()


def _servicer(
    *,
    identity: LineIdentity = _ANALYSED,
    requests: _Requests | None = None,
    runs: ReviewRunRegistry[Any] | None = None,
    runner: object | None = None,
) -> ReviewServicer:
    def make_runner(**_: Any) -> ReviewRunner:
        if runner is not None:
            return runner  # type: ignore[return-value]
        return ReviewRunner(
            rules=_Rules(),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=_clean_judge,
            model=_REVIEWER.reviewer_class,
            language="en",
        )

    return ReviewServicer(
        reader=_StateReader(identity),  # type: ignore[arg-type]
        make_runner=make_runner,
        measurer=_Measurer(),  # type: ignore[arg-type]
        overlays=_Overlays(),  # type: ignore[arg-type]
        project_settings=NoChoice(),
        runs=runs,
        review_requests=requests,  # type: ignore[arg-type]
    )


def _activity(response: GetReviewStateResponse) -> ReviewActivity:
    """The line's activity, which this review-service always says — absent would mean an older one."""
    assert response.activity is not None, "a review-service that keeps requests says what is going on"
    return response.activity


class _Blocked:
    """A runner whose run does not finish until released — a run that is GOING."""

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def run(self, **kwargs: Any) -> Any:
        await self.release.wait()
        return await _Runner().run(**kwargs)


@pytest.mark.asyncio
class TestAPressThatCannotStartIsKept:
    @pytest.mark.parametrize(("identity", "value"), [
        (_NOT_ANALYSED, ReviewNotStarted.LINE_NOT_ANALYSED),
        (_UNKNOWN, ReviewNotStarted.LINE_UNKNOWN),
    ])
    async def test_a_persons_press_on_a_line_not_ready_is_recorded_with_its_refusal(
        self, identity: LineIdentity, value: ReviewNotStarted,
    ) -> None:
        requests = _Requests()

        handle = await _servicer(identity=identity, requests=requests).review_branch(
            _request(requested_by="user-1"),
        )

        assert handle.not_started == value
        [recorded] = requests.recorded
        assert recorded["project_id"] == "pid" and recorded["repo_id"] == "repo"
        assert recorded["branch"] == "feat/x" and recorded["requested_by"] == "user-1"
        assert recorded["last_answer"] == value.name
        assert recorded["last_reason"] == handle.unavailable_reason

    async def test_the_sweeps_own_ask_records_nothing(self) -> None:
        """The control: without it, "recorded" above could be a servicer recording every ask."""
        requests = _Requests()

        await _servicer(identity=_NOT_ANALYSED, requests=requests).review_branch(_request())

        assert requests.recorded == []

    async def test_a_refusal_no_waiting_repairs_is_not_kept(self) -> None:
        requests = _Requests()
        base = LineIdentity(incarnation="7", overlay_tip_sha="t", overlay_base_sha="b",
                            is_base=True)

        handle = await _servicer(identity=base, requests=requests).review_branch(
            _request(requested_by="user-1"),
        )

        assert handle.not_started == ReviewNotStarted.LINE_IS_BASE
        assert requests.recorded == [], "a request nothing can ever serve must not be kept"

    async def test_a_store_that_failed_does_not_change_the_answer_the_person_gets(self) -> None:
        requests = _Requests(fail="state-service is down")

        handle = await _servicer(identity=_NOT_ANALYSED, requests=requests).review_branch(
            _request(requested_by="user-1"),
        )

        assert handle.not_started == ReviewNotStarted.LINE_NOT_ANALYSED
        assert handle.run_id == ""


@pytest.mark.asyncio
class TestARunThatStartsClosesTheRequest:
    async def test_a_dispatched_run_closes_the_lines_request_with_its_id(self) -> None:
        requests = _Requests()

        handle = await _servicer(requests=requests, runner=_Runner()).review_branch(
            _request(requested_by="user-1"),
        )

        assert handle.run_id
        assert requests.dispatched == [{
            "project_id": "pid", "repo_id": "repo", "branch": "feat/x", "run_id": handle.run_id,
        }]

    async def test_the_press_and_the_sweep_are_one_run(self) -> None:
        """`requested_by` stays out of the run's id: two ids would be two paid reviews."""
        blocked = _Blocked()
        runs: ReviewRunRegistry[Any] = ReviewRunRegistry()
        servicer = _servicer(runs=runs, runner=blocked, requests=_Requests())

        pressed = await servicer.review_branch(_request(requested_by="user-1"))
        swept = await servicer.review_branch(_request())
        blocked.release.set()
        await runs.wait(pressed.run_id)

        assert pressed.run_id and pressed.run_id == swept.run_id


@pytest.mark.asyncio
class TestWhatIsGoingOnIsReadBack:
    async def test_a_run_going_for_the_line_is_named_after_a_reload(self) -> None:
        blocked = _Blocked()
        runs: ReviewRunRegistry[Any] = ReviewRunRegistry()
        servicer = _servicer(runs=runs, runner=blocked, requests=_Requests())
        started = await servicer.review_branch(_request(requested_by="user-1"))

        state = await servicer.get_review_state(
            GetReviewStateRequest(project_id="pid", repo_id="repo", branch="feat/x"),
        )
        other = await servicer.get_review_state(
            GetReviewStateRequest(project_id="pid", repo_id="repo", branch="feat/other"),
        )
        blocked.release.set()
        await runs.wait(started.run_id)

        assert _activity(state).run_id == started.run_id
        assert _activity(other).run_id == "", "the control: another line has no run going"

    async def test_an_open_request_is_read_back_with_why_it_waits(self) -> None:
        open_request = ReviewRequest(
            id="r1", project_id="pid", repo_id="repo", branch="feat/x", requested_by="user-1",
            requested_at=1790000000, attempts=2, last_answer="LINE_NOT_ANALYSED",
            last_reason="its analysis has been ordered",
            closed_because=ReviewRequestClosure.UNSPECIFIED,
        )
        servicer = _servicer(requests=_Requests(read=RequestRead(request=open_request)))

        state = await servicer.get_review_state(
            GetReviewStateRequest(project_id="pid", repo_id="repo", branch="feat/x"),
        )

        request = _activity(state).request
        assert request is not None
        assert request.state == ReviewRequestState.OPEN
        assert (request.requested_by, request.requested_at, request.attempts) == (
            "user-1", 1790000000, 2,
        )
        assert request.last_reason == "its analysis has been ordered"

    async def test_a_request_that_could_not_be_read_is_not_shown_as_nobody_asking(self) -> None:
        servicer = _servicer(requests=_Requests(
            read=RequestRead(request=None, unreadable_reason="state-service is down"),
        ))

        state = await servicer.get_review_state(
            GetReviewStateRequest(project_id="pid", repo_id="repo", branch="feat/x"),
        )

        assert _activity(state).request is None
        assert "state-service is down" in _activity(state).request_unreadable_reason

    async def test_the_project_lists_every_line_with_something_going_on(self) -> None:
        blocked = _Blocked()
        runs: ReviewRunRegistry[Any] = ReviewRunRegistry()
        waiting = ReviewRequest(
            id="r2", project_id="pid", repo_id="repo", branch="pull/9", requested_by="user-1",
            requested_at=1790000000, closed_because=ReviewRequestClosure.UNSPECIFIED,
        )
        servicer = _servicer(runs=runs, runner=blocked, requests=_Requests(open_ones=[waiting]))
        started = await servicer.review_branch(_request(requested_by="user-1"))

        listed = await servicer.list_review_activity(ListReviewActivityRequest(project_id="pid"))
        blocked.release.set()
        await runs.wait(started.run_id)

        lines = {(line.repo_id, line.branch): line.activity for line in listed.lines}
        assert set(lines) == {("repo", "feat/x"), ("repo", "pull/9")}
        running, waiting = lines[("repo", "feat/x")], lines[("repo", "pull/9")]
        assert running is not None and waiting is not None, "a listed line says what is going on"
        assert running.run_id == started.run_id
        assert waiting.request is not None
        assert waiting.request.state == ReviewRequestState.OPEN
        assert listed.unavailable_reason == ""


def test_every_refusal_the_rule_keeps_is_one_review_service_can_give() -> None:
    """The rule is kept by NAME (the sweep and the store carry names), so a renamed value would
    leave it silently — unless every name is held to a member of the enum here."""
    members = {member.name for member in ReviewNotStarted}

    assert members >= REPAIRED_BY_WAITING
    assert "LINE_IS_BASE" in members - REPAIRED_BY_WAITING, (
        "the control: a refusal waiting does not repair stays out of the rule"
    )
