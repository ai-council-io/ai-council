"""How a project's tickets may be distilled right now (KC-2.18): its switch, its model and what is left
of its daily budget, read from review-service by the ticket sweep before it hands anything to the
agent.

## What this does NOT do

- Hold the budget against a second sweep running at the same time. The scheduled sweep has a fixed
  id and buffers one firing, so sweeps of one project do not overlap; a sweep started by hand for
  named bindings beside it reads the same spending and can overshoot by one sweep's share. The
  knowledge review holds its budget strictly because its runs DO overlap (graph-service, under a
  lock); tickets have no such concurrency to guard.
- Guess an unknown. Settings that could not be read, or a day's spending that could not be counted
  under a budget, hand nothing out: the tickets stay pending and the next sweep asks again.
"""

from __future__ import annotations

from dataclasses import dataclass

from ai_council_proto.ai_council.review.v1 import GetTicketDistillSettingsRequest, ReviewServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.work_budget import BUDGET_RESETS_AT
from temporalio import activity

from orchestrator_service.config import settings

#: The read's allowance — the workflow's ``start_to_close`` and, under the generic transport deadline,
#: a plain unary call (case 1 of the budgeted-RPC rule: 30 s < 120 s).
TICKET_DISTILL_CONTROLS_TIMEOUT_S = 30


@dataclass
class TicketDistillControls:
    """How the project's tickets are distilled, as review-service read its setting."""

    #: The model the agent runs with: the project's choice, or the installation's first.
    model: str = ""
    #: Switched off, no ticket of the project goes to the agent.
    enabled: bool = True
    #: Tickets handed to the agent per UTC day; None — no limit.
    daily_budget: int | None = None
    #: Tickets handed to the agent since the UTC day began; None — the count could not be read.
    spent_today: int | None = None
    #: Why ``spent_today`` could not be read; "" when it was.
    queue_unknown: str = ""
    #: A stored value nobody can use, in review-service's words; "" — the settings can be used.
    unusable: str = ""


@activity.defn
async def ticket_distill_controls(project_id: str) -> TicketDistillControls:
    """How the project's tickets may be distilled — read before every sweep hands them out."""
    review, channel = create_stub(ReviewServiceStub, settings.review_service_host)
    try:
        answer = await review.get_ticket_distill_settings(
            GetTicketDistillSettingsRequest(project_id=project_id),
        )
    finally:
        await close_channel_safely(channel)
    return TicketDistillControls(
        model=answer.model, enabled=answer.enabled, daily_budget=answer.daily_budget,
        spent_today=answer.queue.spent_today, queue_unknown=answer.queue.unknown_reason,
        unusable=answer.unusable_reason,
    )


def distill_allowance(controls: TicketDistillControls, offered: int) -> tuple[int, str]:
    """How many of ``offered`` tickets may go to the agent now, and why the rest wait — "" when none
    waits for a reason. The tickets not handed out stay pending; nothing is lost by waiting."""
    if not controls.enabled:
        return 0, "the project's ticket distillation is switched off"
    if controls.unusable:
        return 0, controls.unusable
    if controls.daily_budget is None:
        return offered, ""
    if controls.spent_today is None:
        return 0, (
            f"the project has a daily budget of {controls.daily_budget} tickets and how many went "
            f"to the agent today could not be read: {controls.queue_unknown or 'no count was sent'}"
        )
    left = max(0, controls.daily_budget - controls.spent_today)
    if left >= offered:
        return offered, ""
    said = "is spent" if left == 0 else f"leaves {left}"
    return left, (
        f"the project's daily budget of {controls.daily_budget} tickets {said}; the rest wait "
        f"until {BUDGET_RESETS_AT}"
    )
