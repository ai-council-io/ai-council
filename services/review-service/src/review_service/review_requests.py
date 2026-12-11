"""A person's review request, kept where the MR sweep can serve it and the page can read it (ADR-184).

A press of Review that cannot start a run yet — the line is not analysed — used to leave the rest
to the browser tab that pressed: run the branch pass, then ask again. Measured on keycloak
2026-09-29 (!53279): the person moved to another change a minute after pressing, the pass built
the line three minutes later, and nobody ever asked for the review. The request now lives in
state-service; the MR sweep asks review-service for it each tick until a run starts.

**What this does NOT do.** It does not start a run and does not order an analysis — the refusal
that made it a request already ordered one (``overlay_demand``). It does not decide whether a
refusal is worth keeping; the servicer does, by the refusal's value.

Never raises. It sits beside an answer a person reads, and a request that could not be recorded
must not turn that answer into a failure: the cause comes back as a sentence and goes to the log
first, with its traceback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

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
    StateServiceStub,
)
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RequestRead:
    """The line's request as state-service answered: ``None`` when nobody asked lately.

    ``unreadable_reason`` is set exactly when the question could not be asked — a different fact
    from "nobody asked", which the page must not show as the absence of a request.
    """

    request: ReviewRequest | None
    unreadable_reason: str = ""


class ReviewRequests(Protocol):
    """Where a person's review requests are kept; see the module docstring."""

    async def record(
        self, *, project_id: str, repo_id: str, branch: str, requested_by: str,
        last_answer: str, last_reason: str,
    ) -> str: ...

    async def settle_dispatched(
        self, *, project_id: str, repo_id: str, branch: str, run_id: str,
    ) -> str: ...

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> RequestRead: ...

    async def list_open(
        self, *, project_id: str, limit: int,
    ) -> tuple[list[ReviewRequest], str]: ...


class StateReviewRequests:
    """`ReviewRequests` over state-service, the owner of the table (migration 072).

    Takes the stub the service already holds for project settings: one channel per peer, opened
    once, so no second place decides its transport deadline.
    """

    def __init__(self, stub: StateServiceStub) -> None:
        self._stub = stub

    async def record(
        self, *, project_id: str, repo_id: str, branch: str, requested_by: str,
        last_answer: str, last_reason: str,
    ) -> str:
        """Open the person's request, or refresh the line's open one; "" when it landed."""
        try:
            await self._record(RecordReviewRequestRequest(
                project_id=project_id, repo_id=repo_id, branch=branch,
                requested_by=requested_by, last_answer=last_answer, last_reason=last_reason,
            ))
        except Exception as exc:  # noqa: BLE001 - one answer: not kept, and why
            logger.warning(
                "recording the review request for %s/%s failed", repo_id, branch, exc_info=True,
            )
            return f"the review request was not kept: {exc}"
        return ""

    async def settle_dispatched(
        self, *, project_id: str, repo_id: str, branch: str, run_id: str,
    ) -> str:
        """Close the line's open request as served by ``run_id``; "" when done or none was open."""
        try:
            await self._settle(SettleReviewRequestRequest(
                project_id=project_id, repo_id=repo_id, branch=branch,
                close_as=ReviewRequestClosure.DISPATCHED, run_id=run_id,
            ))
        except Exception as exc:  # noqa: BLE001 - the run is going; the record lags
            logger.warning(
                "closing the review request for %s/%s as dispatched failed",
                repo_id, branch, exc_info=True,
            )
            return f"the review request was not closed: {exc}"
        return ""

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> RequestRead:
        try:
            response = await self._get(GetReviewRequestRequest(
                project_id=project_id, repo_id=repo_id, branch=branch,
            ))
        except Exception as exc:  # noqa: BLE001 - "could not ask" is its own answer
            logger.warning(
                "reading the review request for %s/%s failed", repo_id, branch, exc_info=True,
            )
            return RequestRead(request=None, unreadable_reason=f"{exc}")
        return RequestRead(request=response.request if response.found else None)

    async def list_open(
        self, *, project_id: str, limit: int,
    ) -> tuple[list[ReviewRequest], str]:
        try:
            response = await self._list(ListOpenReviewRequestsRequest(
                project_id=project_id, limit=limit,
            ))
        except Exception as exc:  # noqa: BLE001 - "could not ask" is its own answer
            logger.warning(
                "listing the open review requests of %s failed", project_id, exc_info=True,
            )
            return [], f"{exc}"
        return list(response.requests), ""

    # --- the state-service calls, the only places a breaker sees ---------------------
    #
    # Plain unary calls with no budget in their path: the generic transport deadline is the
    # liveness guard (case 1 of the budgeted-RPC rule). The writes are retried because each is
    # naturally idempotent: a record refreshes the line's one open request, and a settle that
    # already landed finds nothing open the second time.

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _record(self, request: RecordReviewRequestRequest) -> ReviewRequest:
        return await self._stub.record_review_request(request)

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _settle(self, request: SettleReviewRequestRequest) -> SettleReviewRequestResponse:
        return await self._stub.settle_review_request(request)

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _get(self, request: GetReviewRequestRequest) -> GetReviewRequestResponse:
        return await self._stub.get_review_request(request)

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _list(
        self, request: ListOpenReviewRequestsRequest,
    ) -> ListOpenReviewRequestsResponse:
        return await self._stub.list_open_review_requests(request)
