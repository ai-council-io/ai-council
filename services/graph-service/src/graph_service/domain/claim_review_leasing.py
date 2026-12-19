"""Lease one line's reviews while holding the project's shared budget lock."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.revision_conflict_review import REASON_REVISION_CONFLICT
from ai_council_shared.work_budget import budget_left, day_start

from graph_service.domain import claim_review_queue as queue
from graph_service.domain.claim_review_allocation import (
    CHANGE,
    CONFLICT,
    FIRST_FULL,
    ORDINARY_KINDS,
    PAIR,
    BatchSpace,
    Head,
    ProbeQuota,
    Seat,
    choose_fair_batch,
    credits_after,
    line_for,
)
from graph_service.domain.claim_review_fair_storage import (
    FIND_LEASE_RECEIPT,
    LEASE_RECEIPT_LABEL,
    PAID_ON_DAY,
    WRITE_LEASE_RECEIPT,
    lease_receipt_fqn,
    lock_project,
    read_allocation,
    write_allocation,
)
from graph_service.domain.claim_reviews import (
    BACKLOG_REASONS,
    REQUEST_LABEL,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    STATE_LABEL,
    review_state_fqn,
)

if TYPE_CHECKING:
    from graph_service.repository import GraphTransaction, Neo4jRepository

_CLASS = f"""CASE
  WHEN r.task = $pair AND $conflict IN coalesce(r.reasons, []) THEN '{CONFLICT}'
  WHEN r.task = $pair THEN '{PAIR}'
  WHEN any(reason IN coalesce(r.reasons, []) WHERE reason IN $backlog) THEN '{FIRST_FULL}'
  ELSE '{CHANGE}' END"""

_SHOWN = "coalesce(r.pair_delivered, r.delivered, 0) > 0"
_HEADS = queue.DUE_CYPHER.replace(
    "WITH r ORDER BY",
    f"  AND ($kind = '' OR ({_CLASS}) = $kind) AND (NOT $automatic OR r.requested_at IS NULL)\nWITH r ORDER BY",
).replace("r.line_fqn AS line_fqn,", f"r.line_fqn AS line_fqn, r.raised_at AS raised, {_SHOWN} AS shown,").replace(
    "MATCH (r:ClaimReviewRequest)",
    "MATCH (r:ClaimReviewRequest)\nUSING INDEX SEEK r:ClaimReviewRequest(project_id, status)",
)
_PROBE_HEADS = queue._for_probes(_HEADS)  # noqa: SLF001 — the queue owns the probe label and entry lookup
_PROBE_HEADS = _PROBE_HEADS.replace("USING INDEX SEEK r:ClaimReviewRequest", "USING INDEX SEEK r:ClaimReviewProbe")


def _requested_heads(query: str) -> str:
    return query.replace(
        queue._REQUESTED_ONLY, "r.requested_at IS NOT NULL",
    ).replace("(project_id, status)", "(project_id, requested_at)").replace(":due", ":requested-heads")


_REQUESTED_HEADS = _requested_heads(_HEADS)
_REQUESTED_PROBE_HEADS = _requested_heads(_PROBE_HEADS)
_FAIR_HEADS = f"""
// claim-review-queue:fair-heads
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, status)
WHERE r.project_id = $pid AND r.status IN [$pending, $leased] AND {queue.DUE_TIME}
  AND r.requested_at IS NULL
WITH r, ({_CLASS}) AS review_kind
WHERE review_kind = $kind OR ($kind = '{PAIR}' AND review_kind = '{CONFLICT}')
WITH r, review_kind, {_SHOWN} AS shown
ORDER BY CASE review_kind WHEN '{CONFLICT}' THEN 0 ELSE 1 END, shown DESC, r.raised_at, r.fqn LIMIT $scan
{queue.DUE_SUBJECTS}
RETURN r.fqn AS fqn, r.line_fqn AS line_fqn, r.raised_at AS raised, shown, review_kind, {queue.DUE_ELIGIBILITY}
"""
_OLDEST_HEADS = _FAIR_HEADS.replace(
    "// claim-review-queue:fair-heads", "// claim-review-queue:oldest-heads",
).replace(
    "USING INDEX SEEK r:ClaimReviewRequest(project_id, status)",
    "USING INDEX SEEK r:ClaimReviewRequest(project_id, raised_at)",
).replace(
    "AND r.requested_at IS NULL", "AND r.requested_at IS NULL AND r.raised_at IS NOT NULL",
).replace(
    f"WHERE review_kind = $kind OR ($kind = '{PAIR}' AND review_kind = '{CONFLICT}')\n", "",
).replace(
    f"ORDER BY CASE review_kind WHEN '{CONFLICT}' THEN 0 ELSE 1 END, shown DESC, r.raised_at, r.fqn",
    "ORDER BY r.raised_at, r.fqn",
)

_READY_AUTOMATIC = f"""
// claim-review-queue:ready-automatic
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(project_id, status)
WHERE r.project_id = $pid AND r.status IN [$pending, $leased] AND {queue.DUE_TIME}
  AND r.requested_at IS NULL
{queue.DUE_SUBJECTS}
WITH r, {queue.DUE_ELIGIBILITY}
WHERE {queue.DUE_READY}
WITH r LIMIT $scan
RETURN count(r) AS ready
"""
_READY_PROBES = queue._for_probes(_READY_AUTOMATIC).replace(
    "USING INDEX SEEK r:ClaimReviewRequest", "USING INDEX SEEK r:ClaimReviewProbe",
)

_LINE_MATERIAL = queue.LINE_DUE_CYPHER.replace(
    "MATCH (r:ClaimReviewRequest)",
    "UNWIND $fqns AS fqn\nMATCH (r:ClaimReviewRequest {fqn: fqn})",
)


@dataclass(frozen=True)
class LeaseOrder:
    project_id: str
    run_id: str
    moment: datetime
    lease_for: timedelta
    space: BatchSpace
    probes: bool
    daily_budget: int | None

    @property
    def stamp(self) -> str:
        return self.moment.isoformat()

    @property
    def until(self) -> str:
        return (self.moment + self.lease_for).isoformat()

    @property
    def day(self) -> str:
        return day_start(self.moment).isoformat()

    @property
    def state(self) -> str:
        return review_state_fqn(self.project_id)

    @property
    def receipt(self) -> str:
        return lease_receipt_fqn(self.project_id, self.run_id, probes=self.probes)


@dataclass(frozen=True)
class HeadSearch:
    probes: bool
    wanted: int
    kind: str = ""
    requested: bool = False
    automatic: bool = False
    oldest: bool = False


@dataclass(frozen=True)
class Selection:
    line: str = ""
    closed: int = 0
    seats: tuple[Seat, ...] = ()
    fqns: tuple[str, ...] = ()
    requested: bool = False


async def _read_heads(
    tx: GraphTransaction, order: LeaseOrder, search: HeadSearch, scan: int,
) -> list[dict[str, Any]]:
    params = dict(
        pid=order.project_id, now=order.stamp,
        scan=scan, kind=search.kind, automatic=search.automatic, requested_only=search.requested,
        code=KNOWLEDGE_REVIEW_TASK_CODE, pair=KNOWLEDGE_REVIEW_TASK_PAIR, active=BRANCH_STATUS_ACTIVE,
        pending=REQUEST_PENDING, leased=REQUEST_LEASED, uid="",
        retired=queue._retired(search.probes), conflict=REASON_REVISION_CONFLICT, backlog=list(BACKLOG_REASONS),
    )
    if search.requested:
        return await tx.query(_REQUESTED_PROBE_HEADS if search.probes else _REQUESTED_HEADS, **params)
    if search.oldest:
        return await tx.query(_OLDEST_HEADS, **params)
    if search.probes:
        return await tx.query(_PROBE_HEADS, **params)
    return await tx.query(_FAIR_HEADS if search.kind else _HEADS, **params)


async def _heads(tx: GraphTransaction, order: LeaseOrder, search: HeadSearch) -> tuple[list[Head], int]:
    closed = 0
    scan = max(queue.DUE_SCAN, search.wanted)
    for _ in range(queue.SEED_ROUNDS):
        rows = await _read_heads(tx, order, search, scan)
        heads, gone = [], []
        for row in rows:
            if cause := queue._closing_cause(row):
                gone.append({"fqn": row["fqn"], "cause": cause})
            else:
                heads.append(Head(
                    str(row["fqn"]), str(row["line_fqn"]), str(row["raised"] or ""),
                    str(row.get("review_kind") or search.kind), bool(row["shown"]),
                ))
        if gone:
            written = await tx.query(
                queue.PROBE_CLOSE_GONE_CYPHER if search.probes else queue.CLOSE_GONE_CYPHER,
                rows=gone, now=order.stamp, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
                obsolete=REQUEST_OBSOLETE,
            )
            closed += int(written[0]["closed"])
        if len(heads) >= search.wanted or len(rows) < scan or not gone:
            return heads[:search.wanted], closed
    return [], closed


async def _candidates(
    repo: Neo4jRepository, tx: GraphTransaction, order: LeaseOrder, selection: Selection, limit: int,
) -> list[dict[str, Any]]:
    params = await queue._line_due_params(repo, order.project_id, selection.line)
    return await tx.query(
        _LINE_MATERIAL if selection.fqns else (queue.PROBE_LINE_DUE_CYPHER if order.probes else queue.LINE_DUE_CYPHER),
        pid=order.project_id, line=selection.line, now=order.stamp,
        scan=len(selection.fqns) or limit * queue.CANDIDATES_PER_SLOT, fqns=list(selection.fqns),
        requested_only=selection.requested, uid="", retired=queue._retired(order.probes), **params,
    )


async def _legacy_selection(
    repo: Neo4jRepository, tx: GraphTransaction, order: LeaseOrder, search: HeadSearch, limit: int,
) -> Selection:
    heads, closed = await _heads(tx, order, search)
    if not heads:
        return Selection(closed=closed)
    seed = heads[0]
    selection = Selection(line=seed.line, closed=closed, requested=search.requested)
    candidates = await _candidates(repo, tx, order, selection, limit)
    fqns = queue.choose_batch(candidates, limit=limit, budget_chars=order.space.chars)
    return Selection(seed.line, closed, fqns=tuple(fqns))


async def _ordinary_heads(
    tx: GraphTransaction, order: LeaseOrder, limit: int,
) -> tuple[list[Head], int]:
    closed = 0
    heads = []
    for kind in ORDINARY_KINDS:
        rows, gone = await _heads(tx, order, HeadSearch(False, limit, kind, automatic=True))
        closed += gone
        heads.extend(rows)
    return heads, closed


async def _ordinary_selection(
    repo: Neo4jRepository, tx: GraphTransaction, order: LeaseOrder, limit: int, credits: tuple[int, ...],
) -> Selection:
    heads, closed = await _ordinary_heads(tx, order, limit * queue.CANDIDATES_PER_SLOT)
    if not heads:
        return Selection(closed=closed)
    if len({head.kind for head in heads}) == 1:
        selection = await _legacy_selection(repo, tx, order, HeadSearch(False, 1, automatic=True), limit)
        return replace(selection, closed=closed + selection.closed)
    oldest, gone = await _heads(tx, order, HeadSearch(False, limit, oldest=True))
    known = {head.fqn for head in heads}
    heads.extend(head for head in oldest if head.fqn not in known)
    line = line_for(heads, credits)
    fqns = tuple(head.fqn for head in heads if head.line == line)
    candidates = await _candidates(repo, tx, order, Selection(line, fqns=fqns), limit)
    materials = {str(row["fqn"]): int(row["chars"]) for row in candidates}
    seats = choose_fair_batch(heads, materials, credits, BatchSpace(limit, order.space.chars))
    return Selection(line, closed + gone, tuple(seats), tuple(seat.fqn for seat in seats))


async def _quota_for_day(tx: GraphTransaction, order: LeaseOrder, prior: ProbeQuota) -> ProbeQuota:
    if order.daily_budget is None:
        return prior
    carry = prior.carry
    if prior.day and prior.day < order.day:
        end = datetime.fromisoformat(prior.day) + timedelta(days=1)
        rows = await tx.query(PAID_ON_DAY, pid=order.project_id, start=prior.day, end=end.isoformat())
        if rows[0]["paid"]:
            carry = prior.remainder
    return ProbeQuota(order.day, order.daily_budget, carry)


async def _ready_count(tx: GraphTransaction, order: LeaseOrder, *, probes: bool, scan: int) -> int:
    rows = await tx.query(
        _READY_PROBES if probes else _READY_AUTOMATIC, pid=order.project_id, now=order.stamp,
        scan=scan, code=KNOWLEDGE_REVIEW_TASK_CODE, pair=KNOWLEDGE_REVIEW_TASK_PAIR,
        active=BRANCH_STATUS_ACTIVE, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
        uid="", retired=queue._retired(probes),
    )
    return int(rows[0]["ready"])


async def _budgeted_limit(
    tx: GraphTransaction, order: LeaseOrder, quota: ProbeQuota,
) -> tuple[int, int | None]:
    if order.daily_budget is None:
        return order.space.limit, None
    spent = (await tx.query(queue.SPENT_CYPHER, pids=[order.project_id], day=order.day))[0]
    left = budget_left(order.daily_budget, int(spent["spent"])) or 0
    limit = min(left, order.space.limit)
    probe_left = max(0, quota.allowance - int(spent["probes_today"]))
    if not left:
        return 0, 0
    if order.probes:
        if await _ready_count(tx, order, probes=False, scan=1):
            limit = min(limit, probe_left)
    elif probe_left and left - limit < probe_left:
        ready = await _ready_count(tx, order, probes=True, scan=probe_left)
        limit = min(limit, max(0, left - ready))
    return limit, left


async def _take(
    tx: GraphTransaction, order: LeaseOrder, selection: Selection,
) -> list[dict[str, Any]]:
    if not selection.fqns:
        return []
    fqns = list(selection.fqns)
    await tx.query(queue.PROBE_LOCK_CYPHER if order.probes else queue.LOCK_CYPHER, fqns=fqns, run=order.run_id)
    rows = await tx.query(
        queue.PROBE_TAKE_CYPHER if order.probes else queue.TAKE_CYPHER,
        fqns=fqns, run=order.run_id, now=order.stamp, until=order.until,
        code=KNOWLEDGE_REVIEW_TASK_CODE, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
        credits={seat.fqn: seat.credit for seat in selection.seats},
    )
    if rows:
        await tx.query(WRITE_LEASE_RECEIPT, fqn=order.receipt, pid=order.project_id, now=order.stamp)
    by_fqn = {str(row["fqn"]): row for row in rows}
    return [by_fqn[fqn] for fqn in fqns if fqn in by_fqn]


async def _held(tx: GraphTransaction, order: LeaseOrder) -> list[dict[str, Any]]:
    return await tx.query(
        queue.PROBE_HELD_CYPHER if order.probes else queue.HELD_CYPHER, pid=order.project_id,
        run=order.run_id, leased=REQUEST_LEASED, code=KNOWLEDGE_REVIEW_TASK_CODE,
    )


@dataclass(frozen=True)
class Taken:
    rows: list[dict[str, Any]]
    line: str = ""
    until: str = ""
    closed: int = 0
    budget_left: int | None = None


async def _take_under_lock(repo: Neo4jRepository, tx: GraphTransaction, order: LeaseOrder) -> Taken:
    await lock_project(tx, order.project_id, order.run_id, order.stamp)
    if rows := await _held(tx, order):
        until = str(rows[0]["lease_until"])
        return Taken(rows, str(rows[0]["line_fqn"]), until) if until >= order.stamp else Taken([])
    if await tx.query(FIND_LEASE_RECEIPT, fqn=order.receipt):
        return Taken([])
    if await tx.query(queue.HOLD_READ_CYPHER, fqn=queue.ACCOUNT_HOLD_FQN, now=order.stamp):
        return Taken([])
    requested = await _legacy_selection(
        repo, tx, order, HeadSearch(order.probes, 1, requested=True), order.space.limit,
    )
    if requested.fqns:
        rows = await _take(tx, order, requested)
        return Taken(rows, requested.line, order.until, requested.closed)
    return await _take_automatic(repo, tx, order, requested.closed)


async def _take_automatic(
    repo: Neo4jRepository, tx: GraphTransaction, order: LeaseOrder, closed: int,
) -> Taken:
    credits, quota = await read_allocation(tx, order.state)
    quota = await _quota_for_day(tx, order, quota)
    limit, left = await _budgeted_limit(tx, order, quota)
    if not limit:
        return Taken([], closed=closed, budget_left=left)
    if order.probes:
        selection = await _legacy_selection(repo, tx, order, HeadSearch(True, 1, automatic=True), limit)
    else:
        selection = await _ordinary_selection(repo, tx, order, limit, credits)
    rows = await _take(tx, order, selection)
    if rows:
        charged = {str(row["fqn"]) for row in rows if row["credit"] is not None}
        credits = credits_after(credits, selection.seats, charged)
        await write_allocation(tx, order.state, credits, quota)
    return Taken(rows, selection.line, order.until, closed + selection.closed, left)


async def _materialize(repo: Neo4jRepository, order: LeaseOrder, taken: Taken) -> queue.Lease:
    lease = await queue._describe_line(
        repo, taken.line, run_id=order.run_id, until=taken.until, closed=taken.closed,
    )
    await queue._fill_lease(repo, order.project_id, lease, taken.rows, None if order.probes else order.stamp)
    if order.daily_budget is not None:
        lease.budget_left = budget_left(order.daily_budget, await queue._spent(repo, order.project_id, order.day))
    return lease


async def lease(repo: Neo4jRepository, order: LeaseOrder) -> queue.Lease:
    result = queue.Lease(run_id=order.run_id)
    for _ in range(3):
        async with repo.write_transaction(
            STATE_LABEL, queue.PROBE_LABEL if order.probes else REQUEST_LABEL, LEASE_RECEIPT_LABEL,
        ) as tx:
            taken = await _take_under_lock(repo, tx, order)
        taken = replace(taken, closed=taken.closed + result.closed)
        if not taken.rows:
            return queue.Lease(run_id=order.run_id, closed=taken.closed, budget_left=taken.budget_left)
        result = await _materialize(repo, order, taken)
        if result.items:
            return result
    return result
