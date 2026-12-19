"""Wire projection of the queue aggregates shared by settings and panel 07."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.common.v1 import (
    KnowledgeReviewQueueDiagnostics,
    ReviewQueueBalance,
    ReviewQueueDay,
    ReviewQueueFlow,
    ReviewQueueProbeShare,
    ReviewQueueStock,
)

if TYPE_CHECKING:
    from graph_service.domain.claim_review_diagnostics import Day, QueueDiagnostics


def _day_message(day: Day, diagnostics: QueueDiagnostics) -> ReviewQueueDay:
    observed = diagnostics.observed_stock_by_day.get(day.date_utc)
    return ReviewQueueDay(
        date_utc=day.date_utc.isoformat(), partial=day.partial,
        by_kind={kind: ReviewQueueFlow(**asdict(flow)) for kind, flow in day.by_kind.items()},
        observed_at=observed[0].isoformat() if observed else None,
        observed_open=observed[1] if observed else None,
    )


def _balance_message(diagnostics: QueueDiagnostics) -> ReviewQueueBalance | None:
    balance = diagnostics.balance
    if balance is None:
        return None
    return ReviewQueueBalance(
        baseline_at=balance.baseline_at.isoformat(), baseline_open=balance.baseline_open,
        observed_change=balance.observed_change, recorded_change=balance.recorded_change, residual=balance.residual,
    )


def diagnostics_message(diagnostics: QueueDiagnostics) -> KnowledgeReviewQueueDiagnostics:
    # Current budget and switch are read from project settings, which own those controls.
    return KnowledgeReviewQueueDiagnostics(
        as_of=diagnostics.as_of.isoformat(), unique_entries=diagnostics.unique_entries,
        stock={kind: ReviewQueueStock(**asdict(stock)) for kind, stock in diagnostics.stock.items()},
        days=[_day_message(day, diagnostics) for day in diagnostics.days],
        last_answer_in_window={kind: at.isoformat() for kind, at in diagnostics.last_answer_in_window.items()},
        last_take_in_window={kind: at.isoformat() for kind, at in diagnostics.last_take_in_window.items()},
        balance=_balance_message(diagnostics), today_spent=diagnostics.today_spent,
        account_hold_until=diagnostics.account_hold_until, worker_unreached_at=diagnostics.worker_unreached_at,
        probe_share=ReviewQueueProbeShare(**asdict(diagnostics.probe_share)) if diagnostics.probe_share else None,
    )
