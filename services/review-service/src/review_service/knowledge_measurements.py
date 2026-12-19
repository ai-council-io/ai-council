"""How each knowledge reviewer measured on a project, read from graph-service (R-KR-20, R-KR-39).

graph-service keeps the measurements of the knowledge reviewer — one known-answer set per reviewer,
the reviewer being a prompt and a model — and answers each reviewer's latest finished one. This
adapter keeps those made with the prompt the reviewer answers with NOW: a measurement of another
prompt speaks for a reviewer that no longer answers.

**What this does NOT do.** It does not judge a measurement: the bounds and the precision are
graph-service's, carried as they come, unset where nothing could be bounded. It does not cache: the
settings page and every run read the measurements as they stand. A measurement answered by several
models is kept under the name graph-service gave it (``mixed``), which no offered model carries — so
it is never read as any one model's.
"""

from __future__ import annotations

from typing import Protocol

from ai_council_proto.ai_council.graph.v1 import (
    GetKnowledgeReviewQueueRequest,
    GraphServiceStub,
    KnowledgeReviewCalibration,
    KnowledgeReviewQueue,
    ListKnowledgeReviewCalibrationsRequest,
    ListKnowledgeReviewCalibrationsResponse,
)
from ai_council_proto.ai_council.review.v1 import AgentWorkQueue
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from ai_council_shared.work_budget import BUDGET_RESETS_AT, budget_left

from review_service.domain.knowledge_review_settings import KnowledgeQueue, Measurement, Measurements


def measurements_from(response: ListKnowledgeReviewCalibrationsResponse) -> Measurements:
    """graph-service's answer, kept to the prompt the reviewer answers with now.

    The one producer of `Measurements`: a bound graph-service could not compute arrives unset and
    stays None — never a 0 that would read as a measurement. The R-KR-51 verdict is copied as
    graph-service decided it (KR-33): the same fields panel 07 reads off the same message.
    """
    current = response.live_prompt_identity
    by_model: dict[str, Measurement] = {}
    if current:
        for calibration in response.calibrations:
            if calibration.prompt_identity != current or not calibration.model:
                continue
            by_model.setdefault(calibration.model, _measurement(calibration))
    return Measurements(by_model=by_model, current_prompt=current)


def _measurement(calibration: KnowledgeReviewCalibration) -> Measurement:
    return Measurement(
        precision_lower=calibration.precision_lower,
        probes=calibration.probes,
        finished_at=calibration.finished_at,
        second_opinion_needed=calibration.second_opinion_needed,
        code_task_not_judged=calibration.code_task_not_judged,
        fixture_holds=calibration.fixture_holds,
        fixture_wrong=calibration.fixture_wrong,
        fixture_outdated=calibration.fixture_outdated,
        fixture_outdated_marked=calibration.fixture_outdated_marked,
        fixture_control=calibration.fixture_control,
    )


class KnowledgeMeasurements(Protocol):
    """Where review-service reads how each knowledge reviewer measured on a project."""

    async def of(self, project_id: str) -> Measurements: ...


class GraphKnowledgeMeasurements:
    """`KnowledgeMeasurements` over graph-service's `ListKnowledgeReviewCalibrations`."""

    def __init__(self, stub: GraphServiceStub) -> None:
        self._stub = stub

    async def of(self, project_id: str) -> Measurements:
        """The measurements made with the prompt the project's reviewer answers with now."""
        return measurements_from(await self._list(project_id))

    @circuit_breaker("review.graph", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _list(self, project_id: str) -> ListKnowledgeReviewCalibrationsResponse:
        # A plain unary read with no budget anywhere in its path: the generic transport deadline
        # is the liveness guard (case 1 of the budgeted-RPC rule).
        return await self._stub.list_knowledge_review_calibrations(
            ListKnowledgeReviewCalibrationsRequest(project_id=project_id),
        )


class KnowledgeQueues(Protocol):
    """Where review-service reads what waits for a project's knowledge reviewer (KC-2.18)."""

    async def of(self, project_id: str, *, include_diagnostics: bool = False) -> KnowledgeQueue: ...


class GraphKnowledgeQueues:
    """`KnowledgeQueues` over graph-service's `GetKnowledgeReviewQueue` — the queue's own counts."""

    def __init__(self, stub: GraphServiceStub) -> None:
        self._stub = stub

    async def of(self, project_id: str, *, include_diagnostics: bool = False) -> KnowledgeQueue:
        answer = await self._read(GetKnowledgeReviewQueueRequest(
            project_id=project_id, include_diagnostics=include_diagnostics,
        ))
        # `paused_at` stays behind: the page reads the switch from the project's own settings.
        return KnowledgeQueue(
            waiting=answer.waiting, probes_waiting=answer.probes_waiting, spent_today=answer.taken_today,
            probes_today=answer.probes_today, requested=answer.requested,
            read_waiting=answer.read_waiting, read_window_days=answer.read_window_days,
            waiting_code=answer.waiting_code, waiting_pairs=answer.waiting_pairs,
            taken_today_code=answer.taken_today_code, taken_today_pairs=answer.taken_today_pairs,
            diagnostics=answer.diagnostics,
        )

    @circuit_breaker("review.graph", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _read(self, request: GetKnowledgeReviewQueueRequest) -> KnowledgeReviewQueue:
        # A plain unary read with no budget anywhere in its path: the generic transport deadline
        # is the liveness guard (case 1 of the budgeted-RPC rule).
        return await self._stub.get_knowledge_review_queue(request)


def work_queue_message(queue: KnowledgeQueue | str, budget: int | None) -> AgentWorkQueue:
    """The queue the page shows — every count unset, and the reason said, when it could not be read."""
    if isinstance(queue, str):
        return AgentWorkQueue(resets_at=BUDGET_RESETS_AT, unknown_reason=queue)
    return AgentWorkQueue(
        waiting=queue.waiting, probes_waiting=queue.probes_waiting, spent_today=queue.spent_today,
        probes_today=queue.probes_today,
        budget_left=budget_left(budget, queue.spent_today), resets_at=BUDGET_RESETS_AT,
        requested=queue.requested, read_waiting=queue.read_waiting, read_window_days=queue.read_window_days,
        waiting_code=queue.waiting_code, waiting_pairs=queue.waiting_pairs,
        taken_today_code=queue.taken_today_code, taken_today_pairs=queue.taken_today_pairs,
        diagnostics=queue.diagnostics,
    )
