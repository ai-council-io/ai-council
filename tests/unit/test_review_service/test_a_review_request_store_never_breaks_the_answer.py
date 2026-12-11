"""review-service keeps a person's review request in state-service, and a failed store never breaks an answer (ADR-184).

The adapter sits beside answers a person reads — the refusal of a press, the state of a line —
so a store that could not be reached must come back as a SENTENCE, logged with its traceback,
never as an exception that turns the answer into a transport error.

The fixtures are the real state-service messages, not dictionaries: a fake that returned
"convenient" shapes would agree with an adapter that is wrong about the wire.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetReviewRequestRequest,
    GetReviewRequestResponse,
    ListOpenReviewRequestsRequest,
    ListOpenReviewRequestsResponse,
    RecordReviewRequestRequest,
    ReviewRequest,
    ReviewRequestClosure,
    SettleReviewRequestRequest,
    SettleReviewRequestResponse,
)
from ai_council_shared.resilience import get_all_breakers
from grpclib import GRPCError
from grpclib.const import Status
from review_service.review_requests import StateReviewRequests

_OPEN = ReviewRequest(
    id="r1", project_id="pid", repo_id="repo", branch="pull/53279", requested_by="user-1",
    requested_at=1790000000, last_answer="LINE_NOT_ANALYSED",
    last_reason="its analysis has been ordered",
)


class _State:
    """The four state-service RPCs the adapter calls, answering with real messages."""

    def __init__(self, *, refuse: str = "", found: ReviewRequest | None = None) -> None:
        self.calls: list[Any] = []
        self._refuse = refuse
        self._found = found

    def _maybe_refuse(self) -> None:
        # INVALID_ARGUMENT is not retried, so the failure path is measured without backoff.
        if self._refuse:
            raise GRPCError(Status.INVALID_ARGUMENT, self._refuse)

    async def record_review_request(self, request: RecordReviewRequestRequest) -> ReviewRequest:
        self.calls.append(request)
        self._maybe_refuse()
        return _OPEN

    async def settle_review_request(
        self, request: SettleReviewRequestRequest,
    ) -> SettleReviewRequestResponse:
        self.calls.append(request)
        self._maybe_refuse()
        return SettleReviewRequestResponse(settled=True, request=_OPEN)

    async def get_review_request(self, request: GetReviewRequestRequest) -> GetReviewRequestResponse:
        self.calls.append(request)
        self._maybe_refuse()
        if self._found is None:
            return GetReviewRequestResponse(found=False)
        return GetReviewRequestResponse(found=True, request=self._found)

    async def list_open_review_requests(
        self, request: ListOpenReviewRequestsRequest,
    ) -> ListOpenReviewRequestsResponse:
        self.calls.append(request)
        self._maybe_refuse()
        return ListOpenReviewRequestsResponse(requests=[_OPEN], open_total=1)


def _close_the_breaker() -> None:
    breaker = get_all_breakers().get("review.state")
    if breaker is not None:
        breaker.close()


@pytest.fixture(autouse=True)
def _fresh_breaker() -> Any:  # noqa: ANN401
    """The breaker is process-wide: another test's failures must not open it here."""
    _close_the_breaker()
    yield
    _close_the_breaker()


def _store(state: _State) -> StateReviewRequests:
    return StateReviewRequests(state)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestWhatReachesTheStore:
    async def test_a_press_is_recorded_with_the_person_and_the_refusal(self) -> None:
        state = _State()

        failed = await _store(state).record(
            project_id="pid", repo_id="repo", branch="pull/53279", requested_by="user-1",
            last_answer="LINE_NOT_ANALYSED", last_reason="its analysis has been ordered",
        )

        assert failed == ""
        assert state.calls == [RecordReviewRequestRequest(
            project_id="pid", repo_id="repo", branch="pull/53279", requested_by="user-1",
            last_answer="LINE_NOT_ANALYSED", last_reason="its analysis has been ordered",
        )]

    async def test_a_dispatched_run_closes_the_request_with_its_id(self) -> None:
        state = _State()

        failed = await _store(state).settle_dispatched(
            project_id="pid", repo_id="repo", branch="pull/53279", run_id="run-1",
        )

        assert failed == ""
        [sent] = state.calls
        assert sent.close_as == ReviewRequestClosure.DISPATCHED
        assert (sent.branch, sent.run_id) == ("pull/53279", "run-1")

    async def test_a_found_request_comes_back_and_nobody_asking_is_none(self) -> None:
        found = await _store(_State(found=_OPEN)).read(
            project_id="pid", repo_id="repo", branch="pull/53279",
        )
        nobody = await _store(_State()).read(
            project_id="pid", repo_id="repo", branch="pull/1",
        )

        assert found.request == _OPEN and found.unreadable_reason == ""
        assert nobody.request is None and nobody.unreadable_reason == ""


@pytest.mark.asyncio
class TestAFailedStoreIsASentence:
    async def test_every_call_answers_with_the_cause_and_logs_it(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        store = _store(_State(refuse="state-service refused the request"))

        with caplog.at_level(logging.WARNING, logger="review_service.review_requests"):
            recorded = await store.record(
                project_id="pid", repo_id="repo", branch="pull/1", requested_by="user-1",
                last_answer="LINE_NOT_ANALYSED", last_reason="r",
            )
            settled = await store.settle_dispatched(
                project_id="pid", repo_id="repo", branch="pull/1", run_id="run-1",
            )
            read = await store.read(project_id="pid", repo_id="repo", branch="pull/1")
            listed, unlisted = await store.list_open(project_id="pid", limit=50)

        for sentence in (recorded, settled, read.unreadable_reason, unlisted):
            assert "state-service refused the request" in sentence
        assert read.request is None
        assert listed == []
        assert len(caplog.records) == 4
        assert all(record.exc_info for record in caplog.records), (
            "a degraded answer must leave its traceback in the log"
        )
