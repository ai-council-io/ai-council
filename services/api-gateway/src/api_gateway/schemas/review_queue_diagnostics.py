"""Shared HTTP projection for the two knowledge review queue readers."""

from __future__ import annotations

from ai_council_proto.ai_council.review.v1 import AgentWorkQueue
from pydantic import BaseModel, ConfigDict


class _QueueView(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ReviewQueueStockView(_QueueView):
    pending: int
    leased: int
    ready: int
    deferred: int
    due_to_close: int
    held: int
    owner_requested: int
    waiting_for_worker: int
    waiting_for_retry: int
    unknown_dates: int
    shown_waiting_over_72_h: int
    oldest_ready_age_s: int | None
    quiet: int
    earliest_eligible_at: str | None


class ReviewQueueFlowView(_QueueView):
    created: int | None
    reopened: int | None
    closed_without_model: int | None
    answered: int | None
    other_exits: int | None
    recorded_net_change: int | None
    within_budget: int | None
    owner_takes: int | None
    unknown_exit_dates: int


class ReviewQueueDayView(_QueueView):
    date_utc: str
    partial: bool
    by_kind: dict[str, ReviewQueueFlowView]
    observed_at: str | None
    observed_open: int | None


class ReviewQueueBalanceView(_QueueView):
    baseline_at: str
    baseline_open: int
    observed_change: int
    recorded_change: int
    residual: int


class ReviewQueueProbeShareView(_QueueView):
    daily_budget: int
    allowance: int
    exhausted_while_competing: bool


class ReviewQueueDiagnosticsView(_QueueView):
    as_of: str
    stock: dict[str, ReviewQueueStockView]
    days: list[ReviewQueueDayView]
    last_answer_in_window: dict[str, str]
    last_take_in_window: dict[str, str]
    balance: ReviewQueueBalanceView | None
    today_spent: int
    unique_entries: int
    account_hold_until: str | None
    worker_unreached_at: str | None
    probe_share: ReviewQueueProbeShareView | None = None


class ReviewQueueControlsView(BaseModel):
    enabled: bool | None = None
    daily_budget: int | None = None
    unknown_reason: str | None = None


class AgentWorkQueueSchema(BaseModel):
    """What waits for the project's knowledge reviewer and how much of today's budget it was given
    (KC-2.18). A count review-service could not read is null with ``unknown_reason`` — never a 0,
    which would read as an empty queue or an untouched budget."""

    waiting: int | None = None
    #: A calibration's probes waiting beside the requests (R-KR-20).
    probes_waiting: int | None = None
    spent_today: int | None = None
    #: Of ``spent_today``, the calibration probes — what the measurement took of the day's budget
    #: (KR-18). Null for a queue that has none or could not be read.
    probes_today: int | None = None
    #: Null when there is no limit, or the spending could not be read.
    budget_left: int | None = None
    #: When the day's budget starts again, in words: "00:00 UTC".
    resets_at: str
    unknown_reason: str = ""
    #: Of ``waiting``, the knowledge reviews a person asked for — taken first and outside the
    #: budget (R-KR-53). Null for a queue that has no such requests (ticket distillation) or that
    #: could not be read.
    requested: int | None = None
    #: Of ``waiting``, the knowledge reviews whose entry the hook showed agents whole or quoted in the
    #: last ``read_window_days`` days — taken next (KR-9). Null for a queue that weighs nothing
    #: (ticket distillation) or that could not be read.
    read_waiting: int | None = None
    #: The days ``read_waiting`` covers; 0 — the queue was not told over how many.
    read_window_days: int = 0
    #: Of ``waiting``, the code tasks and the pairs; of ``spent_today``, the code tasks and the pairs beside
    #: ``probes_today`` (KR-27). Null for a queue with no such kinds (ticket distillation), that could not
    #: be read, or whose server is older than the fields — never 0, which would read as none waiting.
    waiting_code: int | None = None
    waiting_pairs: int | None = None
    taken_today_code: int | None = None
    taken_today_pairs: int | None = None
    diagnostics: ReviewQueueDiagnosticsView | None = None


def work_queue_view(queue: AgentWorkQueue) -> AgentWorkQueueSchema:
    return AgentWorkQueueSchema(
        waiting=queue.waiting, probes_waiting=queue.probes_waiting, spent_today=queue.spent_today,
        probes_today=queue.probes_today,
        budget_left=queue.budget_left, resets_at=queue.resets_at, unknown_reason=queue.unknown_reason,
        requested=queue.requested, read_waiting=queue.read_waiting, read_window_days=queue.read_window_days,
        waiting_code=queue.waiting_code, waiting_pairs=queue.waiting_pairs,
        taken_today_code=queue.taken_today_code, taken_today_pairs=queue.taken_today_pairs,
        diagnostics=ReviewQueueDiagnosticsView.model_validate(queue.diagnostics) if queue.diagnostics else None,
    )
