"""What a project's ticket distillation has waiting and spent today, read from state-service (KC-2.18).

state-service owns the ticket records and the distillation journal; this reader asks it the two
counts for the UTC day the reader is in, and the settings page shows them beside the settings. A read
that fails raises: the servicer turns that into a queue the page says it could not read, never into
a zero.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    GetTicketDistillQueueRequest,
    GetTicketDistillQueueResponse,
    StateServiceStub,
)
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from ai_council_shared.work_budget import day_start

from review_service.domain.ticket_distill_settings import TicketQueue


class TicketQueues(Protocol):
    """How much of a project's ticket distillation waits, and how much went to the agent today."""

    async def of(self, project_id: str) -> TicketQueue: ...


class StateTicketQueues:
    """`TicketQueues` over state-service's `GetTicketDistillQueue`, for the UTC day of ``clock``."""

    def __init__(self, stub: StateServiceStub, clock: Callable[[], datetime] | None = None) -> None:
        self._stub = stub
        self._clock = clock or (lambda: datetime.now(UTC))

    async def of(self, project_id: str) -> TicketQueue:
        answer = await self._read(project_id, day_start(self._clock()))
        return TicketQueue(waiting=answer.pending, spent_today=answer.handed_since)

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _read(self, project_id: str, since: datetime) -> GetTicketDistillQueueResponse:
        # A plain unary read with no budget anywhere in its path: the generic transport deadline is
        # the liveness guard (case 1 of the budgeted-RPC rule).
        return await self._stub.get_ticket_distill_queue(GetTicketDistillQueueRequest(
            project_id=project_id, since=Timestamp(seconds=int(since.timestamp())),
        ))
