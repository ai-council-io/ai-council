"""Project-locked accounting shared by lease, WAIT and pair admission."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import base_entity_mark

from graph_service.claim_review_storage import PROBE_WITHIN_BUDGET, REQUEST_WITHIN_BUDGET
from graph_service.domain.claim_review_allocation import INITIAL_CREDITS, ProbeQuota, refund
from graph_service.domain.claim_reviews import review_state_fqn

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import GraphTransaction

LEASE_RECEIPT_LABEL = "ClaimReviewLeaseReceipt"

LOCK_PROJECT = f"""
// claim-review-queue:budget-lock
MERGE (s:KnowledgeReviewState {{project_id: $pid, fqn: $state}})
ON CREATE SET s.enabled_at = $now
SET s:Entity
{base_entity_mark("s")}
SET s.budget_lock = $run
RETURN s.fqn AS fqn
"""

READ_ALLOCATION = """
// claim-review-queue:read-allocation
MATCH (s:KnowledgeReviewState {fqn: $state})
RETURN s.ordinary_credits AS credits, s.probe_quota_day AS quota_day,
       s.probe_quota_budget AS budget, s.probe_quota_carry AS carry
"""

WRITE_ALLOCATION = """
// claim-review-queue:write-allocation
MATCH (s:KnowledgeReviewState {fqn: $state})
SET s.ordinary_credits = $credits, s.probe_quota_day = $quota_day,
    s.probe_quota_budget = $budget, s.probe_quota_carry = $carry
"""

RESTORE_CREDITS = """
// claim-review-queue:restore-credits
MATCH (s:KnowledgeReviewState {fqn: $state})
SET s.ordinary_credits = $credits
"""

PAID_ON_DAY = f"""
// claim-review-queue:paid-on-day
RETURN EXISTS {{
    MATCH (r:ClaimReviewRequest)
    USING INDEX SEEK r:ClaimReviewRequest(project_id, taken_at)
    WHERE r.project_id = $pid AND r.taken_at >= $start AND r.taken_at < $end AND {REQUEST_WITHIN_BUDGET}
}} OR EXISTS {{
    MATCH (p:ClaimReviewProbe)
    USING INDEX SEEK p:ClaimReviewProbe(project_id, taken_at)
    WHERE p.project_id = $pid AND p.taken_at >= $start AND p.taken_at < $end AND {PROBE_WITHIN_BUDGET}
}} AS paid
"""

FIND_LEASE_RECEIPT = f"""
// claim-review-queue:find-lease-receipt
MATCH (receipt:{LEASE_RECEIPT_LABEL} {{fqn: $fqn}})
RETURN receipt.fqn AS fqn
"""

WRITE_LEASE_RECEIPT = f"""
// claim-review-queue:write-lease-receipt
CREATE (receipt:{LEASE_RECEIPT_LABEL}:Entity {{fqn: $fqn, project_id: $pid, issued_at: $now}})
{base_entity_mark("receipt")}
"""

DROP_UNISSUED_RECEIPT = f"""
// claim-review-queue:drop-unissued-receipt
MATCH (receipt:{LEASE_RECEIPT_LABEL} {{fqn: $fqn}})
DELETE receipt
"""


def lease_receipt_fqn(project_id: str, run_id: str, *, probes: bool) -> str:
    queue_kind = "probe" if probes else "ordinary"
    return f"{project_id}::claim-review-lease/{queue_kind}/{run_id}"


async def lock_project(tx: GraphTransaction, project_id: str, run_id: str, stamp: str) -> None:
    await tx.query(LOCK_PROJECT, pid=project_id, state=review_state_fqn(project_id), run=run_id, now=stamp)


async def read_allocation(tx: GraphTransaction, state: str) -> tuple[tuple[int, ...], ProbeQuota]:
    row = (await tx.query(READ_ALLOCATION, state=state))[0]
    credits = tuple(row["credits"] or INITIAL_CREDITS)
    quota = ProbeQuota(str(row["quota_day"] or ""), int(row["budget"] or 0), int(row["carry"] or 0))
    return credits, quota


async def write_allocation(
    tx: GraphTransaction, state: str, credits: tuple[int, ...], quota: ProbeQuota,
) -> None:
    await tx.query(
        WRITE_ALLOCATION, state=state, credits=list(credits),
        quota_day=quota.day, budget=quota.budget, carry=quota.carry,
    )


async def restore_credits(
    tx: GraphTransaction, project_id: str, rejected: Sequence[Mapping[str, Any]],
) -> None:
    seats = [int(row["credit"]) for row in rejected if row.get("credit") is not None]
    if seats:
        state = review_state_fqn(project_id)
        credits, _ = await read_allocation(tx, state)
        await tx.query(RESTORE_CREDITS, state=state, credits=list(refund(credits, seats)))
