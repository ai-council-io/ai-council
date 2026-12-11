"""Record/Settle/List/GetReviewRequest: what reaches the rows, what is refused, what comes back.

The database's half — one open request per line, oldest first, a closed one shown for a day, the
cascade — is pinned against PostgreSQL in
``tests/integration/test_a_review_request_waits_for_its_line_postgres.py``. This file pins the
servicer (ADR-184): the closing enum becomes the stored name and back, a request only a caller
bug produces is refused by name, and "nothing open" is an answer, not an error.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetReviewRequestRequest,
    ListOpenReviewRequestsRequest,
    RecordReviewRequestRequest,
    ReviewRequestClosure,
    SettleReviewRequestRequest,
)
from state_service.models import ReviewRequest as ReviewRequestRow
from state_service.review_storage import OpenReviewRequests, SettledReviewRequest
from state_service.servicer import StateServiceImpl

_PROJECT = "11111111-1111-1111-1111-111111111111"
_REPO = "22222222-2222-2222-2222-222222222222"
_AT = datetime(2026, 9, 29, 6, 47, 6, tzinfo=UTC)


def _row(**overrides: Any) -> ReviewRequestRow:
    """A stand-in for a stored row: the fields the servicer reads, nothing more."""
    fields: dict[str, Any] = {
        "id": "req-1", "project_id": _PROJECT, "repo_id": _REPO, "branch": "pull/53279",
        "requested_by": "user-1", "requested_at": _AT, "attempts": 0,
        "last_answer": "LINE_NOT_ANALYSED", "last_reason": "its analysis has been ordered",
        "last_tried_at": None, "closed_at": None, "closed_because": None, "run_id": "",
    }
    fields.update(overrides)
    return cast(ReviewRequestRow, SimpleNamespace(**fields))


class _Repo:
    """Records what reached the storage calls and answers from what it was given."""

    def __init__(self, *, settled: SettledReviewRequest | None = None,
                 found: ReviewRequestRow | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._settled = settled or SettledReviewRequest(settled=True, request=_row())
        self._found = found

    async def record_review_request(self, **kwargs: Any) -> ReviewRequestRow:
        self.calls.append(("record", kwargs))
        return _row(**{k: v for k, v in kwargs.items() if k in ("last_answer", "last_reason")})

    async def settle_review_request(self, **kwargs: Any) -> SettledReviewRequest:
        self.calls.append(("settle", kwargs))
        return self._settled

    async def list_open_review_requests(self, **kwargs: Any) -> OpenReviewRequests:
        self.calls.append(("list", kwargs))
        return OpenReviewRequests(requests=[_row()], open_total=7)

    async def get_review_request(self, **kwargs: Any) -> ReviewRequestRow | None:
        self.calls.append(("get", kwargs))
        return self._found


def _impl(repo: Any) -> StateServiceImpl:  # noqa: ANN401 — a stand-in for StateRepository
    return StateServiceImpl(repo)


@pytest.mark.asyncio
class TestARequestIsRecordedWhole:
    async def test_the_ask_lands_with_who_asked_and_why_it_waits(self) -> None:
        repo = _Repo()

        answer = await _impl(repo).record_review_request(RecordReviewRequestRequest(
            project_id=_PROJECT, repo_id=_REPO, branch="pull/53279", requested_by="user-1",
            last_answer="LINE_NOT_ANALYSED", last_reason="its analysis has been ordered",
        ))

        [(verb, sent)] = repo.calls
        assert verb == "record"
        assert sent == {
            "project_id": _PROJECT, "repo_id": _REPO, "branch": "pull/53279",
            "requested_by": "user-1", "last_answer": "LINE_NOT_ANALYSED",
            "last_reason": "its analysis has been ordered",
        }
        assert answer.requested_at == int(_AT.timestamp())
        assert answer.closed_because == ReviewRequestClosure.UNSPECIFIED
        assert answer.closed_at == 0 and answer.last_tried_at == 0

    @pytest.mark.parametrize("missing", ["project_id", "repo_id", "branch", "requested_by"])
    async def test_a_request_without_its_line_or_its_person_is_refused_by_name(
        self, missing: str,
    ) -> None:
        fields = {"project_id": _PROJECT, "repo_id": _REPO, "branch": "pull/1",
                  "requested_by": "user-1"}
        fields[missing] = ""
        repo = _Repo()

        with pytest.raises(grpclib.GRPCError) as caught:
            await _impl(repo).record_review_request(RecordReviewRequestRequest(**fields))

        assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert missing in str(caught.value.message)
        assert repo.calls == [], "nothing may be stored for a request refused by name"


@pytest.mark.asyncio
class TestASettleSaysHowItEnded:
    @pytest.mark.parametrize(("closure", "stored"), [
        (ReviewRequestClosure.UNSPECIFIED, None),
        (ReviewRequestClosure.DISPATCHED, "dispatched"),
        (ReviewRequestClosure.REFUSED, "refused"),
        (ReviewRequestClosure.EXPIRED, "expired"),
    ])
    async def test_the_closing_reaches_the_row_by_its_stored_name(
        self, closure: ReviewRequestClosure, stored: str | None,
    ) -> None:
        repo = _Repo()

        await _impl(repo).settle_review_request(SettleReviewRequestRequest(
            project_id=_PROJECT, repo_id=_REPO, branch="pull/1", close_as=closure,
            run_id="run-1",
        ))

        [(_, sent)] = repo.calls
        assert sent["close_as"] == stored

    async def test_the_attempts_key_reaches_the_row(self) -> None:
        """The key the sweep's retried settle is counted once by (the store's half is pinned
        against PostgreSQL in the integration test)."""
        repo = _Repo()

        await _impl(repo).settle_review_request(SettleReviewRequestRequest(
            project_id=_PROJECT, repo_id=_REPO, branch="pull/1",
            close_as=ReviewRequestClosure.UNSPECIFIED, tried_at=1_790_000_000,
        ))

        [(_, sent)] = repo.calls
        assert sent["tried_at"] == 1_790_000_000

    async def test_nothing_open_is_an_answer_not_an_error(self) -> None:
        repo = _Repo(settled=SettledReviewRequest(settled=False, request=None))

        answer = await _impl(repo).settle_review_request(SettleReviewRequestRequest(
            project_id=_PROJECT, repo_id=_REPO, branch="pull/1",
            close_as=ReviewRequestClosure.DISPATCHED, run_id="run-1",
        ))

        assert answer.settled is False

    async def test_a_dispatched_close_without_its_run_is_refused(self) -> None:
        class _Refusing(_Repo):
            async def settle_review_request(self, **kwargs: Any) -> SettledReviewRequest:
                raise ValueError("a review request closed as dispatched names the run it started")

        with pytest.raises(grpclib.GRPCError) as caught:
            await _impl(_Refusing()).settle_review_request(SettleReviewRequestRequest(
                project_id=_PROJECT, repo_id=_REPO, branch="pull/1",
                close_as=ReviewRequestClosure.DISPATCHED,
            ))

        assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestTheSweepAndThePageRead:
    async def test_the_sweep_gets_a_bounded_page_and_the_total(self) -> None:
        repo = _Repo()

        answer = await _impl(repo).list_open_review_requests(
            ListOpenReviewRequestsRequest(project_id="", limit=50),
        )

        assert repo.calls == [("list", {"project_id": "", "limit": 50})]
        assert [r.branch for r in answer.requests] == ["pull/53279"]
        assert answer.open_total == 7

    async def test_an_unbounded_listing_is_refused(self) -> None:
        class _Refusing(_Repo):
            async def list_open_review_requests(self, **kwargs: Any) -> OpenReviewRequests:
                raise ValueError("the open review requests are listed in bounded pages")

        with pytest.raises(grpclib.GRPCError) as caught:
            await _impl(_Refusing()).list_open_review_requests(
                ListOpenReviewRequestsRequest(limit=0),
            )

        assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_nobody_asked_is_found_false(self) -> None:
        answer = await _impl(_Repo(found=None)).get_review_request(GetReviewRequestRequest(
            project_id=_PROJECT, repo_id=_REPO, branch="pull/1",
        ))

        assert answer.found is False

    async def test_a_closed_request_comes_back_with_how_it_ended(self) -> None:
        closed = _row(closed_at=_AT, closed_because="dispatched", run_id="run-9", attempts=2)

        answer = await _impl(_Repo(found=closed)).get_review_request(GetReviewRequestRequest(
            project_id=_PROJECT, repo_id=_REPO, branch="pull/53279",
        ))

        assert answer.found is True
        assert answer.request.closed_because == ReviewRequestClosure.DISPATCHED
        assert answer.request.run_id == "run-9"
        assert answer.request.attempts == 2
        assert answer.request.closed_at == int(_AT.timestamp())
