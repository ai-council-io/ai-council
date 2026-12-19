"""Internal queue aggregates for project settings and system health (KQ-0.5).

Daily flows describe the surviving timestamps of requests. Removed rows, overwritten
transitions and rows without any dated event can escape reconstruction. A sweep's
independent stock count can expose a discrepancy, even when the event rows balance
among themselves. A zero residual can also arise from omissions that cancel out.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.revision_conflict_review import REASON_REVISION_CONFLICT
from ai_council_shared.work_budget import budget_left, day_start

from graph_service.domain.claim_review_allocation import ProbeQuota
from graph_service.domain.claim_review_diagnostic_queries import (
    BATCH_CHECKPOINTS_CYPHER,
    BATCH_FLOW_CYPHER,
    BATCH_STOCK_CYPHER,
    CHECKPOINTS_CYPHER,
    FLOW_CYPHER,
    OBSERVE_CYPHER,
    QUEUE_SUBJECTS_CYPHER,
    STOCK_CYPHER,
)
from graph_service.domain.claim_review_queue import WAITING_FOR_RETRY, WAITING_FOR_WORKER, account_hold
from graph_service.domain.claim_reviews import (
    BACKLOG_REASONS,
    REQUEST_ANSWERED,
    REQUEST_COULD_NOT_REVIEW,
    REQUEST_FAILED,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    REQUEST_REFUSED,
    RETIRED_REASONS,
    review_state_fqn,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

FULL_DAYS = 14
KINDS: tuple[str, ...] = ("code_change", "first_full", "pair", "revision_conflict", "probe", "unattributed")
_ADDITIONS = ("raised_at", "reopened_at")
_EXITS = ("answered_at", "obsoleted_at", "closed_at", "cause_at")


@dataclass(frozen=True)
class Stock:
    """Open requests by queue kind. Age starts at raise, and shown uses the sweep's delivery weight."""

    pending: int = 0
    leased: int = 0
    ready: int = 0
    deferred: int = 0
    due_to_close: int = 0
    held: int = 0
    owner_requested: int = 0
    waiting_for_worker: int = 0
    waiting_for_retry: int = 0
    unknown_dates: int = 0
    shown_waiting_over_72_h: int = 0
    oldest_ready_age_s: int | None = None
    quiet: int = 0
    earliest_eligible_at: str | None = None


@dataclass(frozen=True)
class DailyFlow:
    # None means zero events were preserved with a timestamp and absence cannot be verified.
    created: int | None
    reopened: int | None
    closed_without_model: int | None
    answered: int | None
    other_exits: int | None
    recorded_net_change: int | None
    within_budget: int | None
    owner_takes: int | None
    unknown_exit_dates: int


@dataclass(frozen=True)
class Day:
    date_utc: date
    partial: bool
    by_kind: Mapping[str, DailyFlow]


@dataclass(frozen=True)
class Balance:
    baseline_at: datetime
    baseline_open: int
    observed_change: int
    recorded_change: int

    @property
    def residual(self) -> int:
        return self.observed_change - self.recorded_change


@dataclass(frozen=True)
class ProbeShare:
    daily_budget: int
    allowance: int
    exhausted_while_competing: bool


@dataclass(frozen=True)
class QueueDiagnostics:
    as_of: datetime
    paused_at: str | None
    observed_stock_by_day: Mapping[date, tuple[datetime, int]]
    stock: Mapping[str, Stock]
    days: tuple[Day, ...]
    last_answer_in_window: Mapping[str, datetime]
    last_take_in_window: Mapping[str, datetime]
    balance: Balance | None
    today_budget: int | None
    today_spent: int
    unique_entries: int
    account_hold_until: str | None
    worker_unreached_at: str | None
    probe_share: ProbeShare | None = None

    @property
    def today_budget_left(self) -> int | None:
        return budget_left(self.today_budget, self.today_spent)


def _stock_by_kind(rows: Sequence[dict[str, Any]], moment: datetime) -> dict[str, Stock]:
    stock = dict.fromkeys(KINDS, Stock())
    for row in rows:
        kind = row["kind"]
        oldest = row["oldest_ready_at"]
        age = max(0, int((moment - datetime.fromisoformat(oldest)).total_seconds())) if oldest else None
        values = {
            key: int(value) for key, value in row.items()
            if key not in {"kind", "oldest_ready_at", "earliest_eligible_at", "automatic_ready"}
        }
        stock[kind] = Stock(oldest_ready_age_s=age, earliest_eligible_at=row["earliest_eligible_at"], **values)
    return stock


def _net(events: Mapping[str, int]) -> int:
    return sum(events.get(event, 0) for event in _ADDITIONS) - sum(events.get(event, 0) for event in _EXITS)


def _daily_flow(rows: Mapping[str, dict[str, Any]]) -> DailyFlow:
    events = {event: int(row["events"]) for event, row in rows.items()}
    taken = rows.get("taken_at")
    spend = int(taken["budgeted"]) if taken else None
    return DailyFlow(
        created=events.get("raised_at"), reopened=events.get("reopened_at"),
        closed_without_model=events.get("obsoleted_at"), answered=events.get("answered_at"),
        other_exits=(events.get("closed_at", 0) + events.get("cause_at", 0)) or None,
        recorded_net_change=_net(events) if any(event in events for event in (*_ADDITIONS, *_EXITS)) else None,
        within_budget=spend, owner_takes=int(taken["events"]) - spend if taken and spend is not None else None,
        unknown_exit_dates=int(rows.get("raised_at", {}).get("unknown_exit_dates", 0)),
    )


def _days(events: Sequence[dict[str, Any]], today: date) -> tuple[Day, ...]:
    groups: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for row in events:
        groups.setdefault((row["day"], row["kind"]), {})[row["event"]] = row
    days = (today - timedelta(days=ago) for ago in range(FULL_DAYS, -1, -1))
    return tuple(
        Day(day, day == today, {
            kind: _daily_flow(groups.get((day.isoformat(), kind), {})) for kind in KINDS
        })
        for day in days
    )


def _latest(rows: Sequence[dict[str, Any]], event: str) -> dict[str, datetime]:
    latest: dict[str, datetime] = {}
    for row in rows:
        if row["event"] == event:
            stamp = datetime.fromisoformat(row["latest"])
            kind = row["kind"]
            latest[kind] = max(latest.get(kind, stamp), stamp)
    return latest


def _observations(
    state: Mapping[str, Any], since: datetime, now: datetime,
) -> dict[date, tuple[datetime, int]]:
    low, high = since.isoformat(), now.isoformat()
    times, counts = state.get("observed_at") or (), state.get("observed_stock") or ()
    observations = {}
    for stamp, stock in zip(times, counts, strict=True):
        if low <= stamp < high:
            observed = datetime.fromisoformat(stamp)
            observations[observed.date()] = (observed, int(stock))
    return observations


def _balance(
    baseline: tuple[datetime, int] | None, stock: Mapping[str, Stock], events: Sequence[dict[str, Any]],
) -> Balance | None:
    if baseline is None:
        return None
    counts: dict[str, int] = {}
    for row in events:
        event = row["event"]
        counts[event] = counts.get(event, 0) + int(row["since_baseline"])
    stamp, opening = baseline
    current = sum(value.pending + value.leased for value in stock.values())
    return Balance(stamp, opening, current - opening, _net(counts))


async def observe_review_queue(repo: Neo4jRepository, *, project_id: str, now: datetime | None = None) -> bool:
    """Save the first independent open-stock count per UTC day for queue reconciliation."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    day = day_start(moment)
    rows = await repo.query(
        OBSERVE_CYPHER, pid=project_id, state=review_state_fqn(project_id),
        now=moment.isoformat(), day=day.isoformat(), since=(day - timedelta(days=FULL_DAYS)).isoformat(),
        pending=REQUEST_PENDING, leased=REQUEST_LEASED,
    )
    return bool(rows)


def _stock_parameters(moment: datetime) -> dict[str, Any]:
    return dict(
        now=moment.isoformat(), older=(moment - timedelta(hours=72)).isoformat(),
        pending=REQUEST_PENDING, leased=REQUEST_LEASED, code=KNOWLEDGE_REVIEW_TASK_CODE,
        pair=KNOWLEDGE_REVIEW_TASK_PAIR, active=BRANCH_STATUS_ACTIVE, uid="", retired=sorted(RETIRED_REASONS),
        conflict=REASON_REVISION_CONFLICT, backlog=list(BACKLOG_REASONS), worker=WAITING_FOR_WORKER,
        retry=WAITING_FOR_RETRY,
    )


def _event_parameters(moment: datetime, since: datetime) -> dict[str, Any]:
    return dict(
        now=moment.isoformat(), since=since.isoformat(),
        code=KNOWLEDGE_REVIEW_TASK_CODE, pair=KNOWLEDGE_REVIEW_TASK_PAIR, conflict=REASON_REVISION_CONFLICT,
        backlog=list(BACKLOG_REASONS), answered=REQUEST_ANSWERED, obsolete=REQUEST_OBSOLETE,
        failed=REQUEST_FAILED, review_closed=[REQUEST_REFUSED, REQUEST_COULD_NOT_REVIEW],
    )


def _subject_parameters() -> dict[str, Any]:
    return dict(pending=REQUEST_PENDING, leased=REQUEST_LEASED, pair=KNOWLEDGE_REVIEW_TASK_PAIR,
                conflict=REASON_REVISION_CONFLICT, worker=WAITING_FOR_WORKER)


def _current_worker_mark(mark: str | None, events: Sequence[dict[str, Any]], moment: datetime) -> str | None:
    if not mark or not day_start(moment).isoformat() <= mark <= moment.isoformat():
        return None
    reached = (row["latest"] for row in events if row["event"] in ("answered_at", "closed_at", "cause_at"))
    return mark if max(reached, default="") <= mark else None


@dataclass(frozen=True)
class _QueueRows:
    stock: Sequence[dict[str, Any]]
    events: Sequence[dict[str, Any]]
    subjects: Mapping[str, Any]
    observations: Mapping[date, tuple[datetime, int]]


def _probe_share(rows: _QueueRows, day: Day, moment: datetime) -> ProbeShare | None:
    quota_day = rows.subjects.get("quota_day")
    if not isinstance(quota_day, str) or quota_day != day_start(moment).isoformat():
        return None
    quota = ProbeQuota(quota_day, int(rows.subjects["quota_budget"]), int(rows.subjects["quota_carry"]))
    ready = {row["kind"]: int(row["automatic_ready"]) for row in rows.stock}
    competing = ready.get("probe", 0) > 0 and any(count for kind, count in ready.items() if kind != "probe")
    spent = day.by_kind["probe"].within_budget or 0
    return ProbeShare(quota.budget, quota.allowance, competing and spent >= quota.allowance)


def _diagnostics(
    rows: _QueueRows, moment: datetime, daily_budget: int | None, hold_until: str | None,
) -> QueueDiagnostics:
    stock = _stock_by_kind(rows.stock, moment)
    days = _days(rows.events, moment.date())
    baseline = next(iter(rows.observations.values()), None)
    return QueueDiagnostics(
        as_of=moment, paused_at=rows.subjects.get("paused_at"), stock=stock, days=days,
        observed_stock_by_day=rows.observations,
        last_answer_in_window=_latest(rows.events, "answered_at"), last_take_in_window=_latest(rows.events, "taken_at"),
        balance=_balance(baseline, stock, rows.events), today_budget=daily_budget,
        today_spent=sum(flow.within_budget or 0 for flow in days[-1].by_kind.values()),
        unique_entries=int(rows.subjects["unique_entries"]), account_hold_until=hold_until,
        worker_unreached_at=_current_worker_mark(rows.subjects.get("worker_unreached_at"), rows.events, moment),
        probe_share=_probe_share(rows, days[-1], moment),
    )


async def review_queue_diagnostics(
    repo: Neo4jRepository, *, project_id: str, now: datetime | None = None, daily_budget: int | None = None,
) -> QueueDiagnostics:
    """Return one project's aggregate queue observations. Readiness covers the queue's seed checks.

    The caller supplies the effective project budget. The project state carries historical stock,
    while configuration owns the current limit. Last-answer and last-take times cover the same
    fixed window as the daily flows. Current stock is read from the queue at call time. Code tasks
    with a recorded question use that form, pending code tasks use their reasons, and legacy takes
    without either a recorded form or a whole-review reason are unattributed.
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    since = day_start(moment) - timedelta(days=FULL_DAYS)
    rows = await repo.query(CHECKPOINTS_CYPHER, state=review_state_fqn(project_id))
    state = rows[0] if rows else {}
    observations = _observations(state, since, moment)
    baseline = next(iter(observations.values()), None)
    stock = await repo.query(STOCK_CYPHER, pid=project_id, **_stock_parameters(moment))
    events = await repo.query(
        FLOW_CYPHER, pid=project_id, baseline=baseline[0].isoformat() if baseline else None,
        **_event_parameters(moment, since),
    )
    subjects = await repo.query(QUEUE_SUBJECTS_CYPHER, targets=[{"pid": project_id}], **_subject_parameters())
    hold = await account_hold(repo, now=moment)
    return _diagnostics(_QueueRows(stock, events, state | subjects[0], observations), moment, daily_budget,
                        hold.until if hold else None)


def _by_project(records: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in records:
        project_id = row["project_id"]
        groups.setdefault(project_id, []).append({
            key: value for key, value in row.items() if key not in {"project_id", "pid", "baseline", "state"}
        })
    return groups


def _event_targets(
    observations: Mapping[str, Mapping[date, tuple[datetime, int]]],
) -> list[dict[str, str | None]]:
    return [{"pid": pid, "baseline": min(samples.values())[0].isoformat() if samples else None}
            for pid, samples in observations.items()]


async def review_queue_diagnostics_by_project(
    repo: Neo4jRepository, project_ids: Sequence[str], *, now: datetime,
) -> dict[str, QueueDiagnostics]:
    """Read the bounded queue observations for panel 07 in a fixed number of graph queries."""
    if not project_ids:
        return {}
    since = day_start(now) - timedelta(days=FULL_DAYS)
    targets = [{"pid": pid, "state": review_state_fqn(pid)} for pid in project_ids]
    states = _by_project(await repo.query(BATCH_CHECKPOINTS_CYPHER, targets=targets))
    observations = {pid: _observations(states.get(pid, [{}])[0], since, now) for pid in project_ids}
    stock = _by_project(await repo.query(BATCH_STOCK_CYPHER, targets=targets, **_stock_parameters(now)))
    events = _by_project(await repo.query(
        BATCH_FLOW_CYPHER, targets=_event_targets(observations), **_event_parameters(now, since),
    ))
    subjects = _by_project(await repo.query(QUEUE_SUBJECTS_CYPHER, targets=targets, **_subject_parameters()))
    hold = await account_hold(repo, now=now)
    return {
        pid: _diagnostics(_QueueRows(stock.get(pid, ()), events.get(pid, ()),
                                    states.get(pid, [{}])[0] | subjects[pid][0], observations[pid]),
                          now, None, hold.until if hold else None)
        for pid in project_ids
    }
