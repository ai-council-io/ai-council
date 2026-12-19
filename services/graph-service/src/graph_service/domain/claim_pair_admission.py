"""Admit ordinary pair reviews once per two texts on a line incarnation.

An unexpired lease reserves its texts but does not prove they were reviewed.
Leases issued before reservations existed have no material hashes to compare.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR

from graph_service.domain.claim_review_fair_storage import (
    DROP_UNISSUED_RECEIPT,
    lease_receipt_fqn,
    lock_project,
    restore_credits,
)
from graph_service.domain.claim_reviews import (
    REASON_SIMILAR_ENTRY,
    REQUEST_ANSWERED,
    REQUEST_LABEL,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    STATE_LABEL,
)

if TYPE_CHECKING:
    from graph_service.domain.claim_review_queue import Lease, LeasedReview
    from graph_service.repository import Neo4jRepository

_REVIEWED = "the same two texts have already been reviewed on this line"
_IN_REVIEW = "another request is reviewing the same two texts on this line"

#: Separate statement so the next transaction reads the first one's committed reservation.
_LOCK_LINE = """
// claim-pair-admission:lock-line
MATCH (b:Branch {fqn: $line})
SET b.pair_admission_lock = true
REMOVE b.pair_admission_lock
"""

_PREVIOUS = """
// claim-pair-admission:previous
UNWIND $pairs AS pair
OPTIONAL MATCH (old:ClaimReviewRequest)
USING INDEX SEEK old:ClaimReviewRequest(project_id, entry_fqn)
WHERE old.project_id = $pid AND old.entry_fqn IN [pair.entry, pair.other]
  AND old.line_fqn = $line AND coalesce(old.incarnation, '1') = $incarnation AND old.task = $task
  AND old.fqn <> pair.fqn
  AND old.other_entry_fqn = CASE old.entry_fqn WHEN pair.entry THEN pair.other ELSE pair.entry END
WITH pair, old,
  CASE old.entry_fqn WHEN pair.entry THEN pair.hash ELSE pair.other_hash END AS hash,
  CASE old.entry_fqn WHEN pair.entry THEN pair.other_hash ELSE pair.hash END AS other_hash
RETURN pair.fqn AS fqn,
  count(CASE WHEN old.status = $answered AND old.reviewed_hash = hash
             AND old.other_reviewed_hash = other_hash THEN 1 END) > 0 AS answered,
  max(CASE WHEN old.status = $leased AND old.lease_until > $now
           AND old.leased_pair_hash = hash AND old.leased_other_pair_hash = other_hash
           THEN old.lease_until END) AS busy_until
"""

_APPLY = """
// claim-pair-admission:apply
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
SET r.pair_admission_lock = true
REMOVE r.pair_admission_lock
WITH r, row WHERE r.status = $leased AND r.lease_run = $run AND r.lease_until > $now
WITH r, row, r.ordinary_credit AS credit
FOREACH (_ IN CASE row.status WHEN $leased THEN [1] ELSE [] END |
  SET r.leased_pair_hash = row.hash, r.leased_other_pair_hash = row.other_hash)
FOREACH (_ IN CASE row.status WHEN $obsolete THEN [1] ELSE [] END |
  SET r.status = $obsolete, r.obsoleted_at = $now, r.cause = $reviewed)
FOREACH (_ IN CASE row.status WHEN $pending THEN [1] ELSE [] END |
  SET r.status = $pending, r.not_before = row.until, r.cause = $in_review)
FOREACH (_ IN CASE row.status WHEN $leased THEN [] ELSE [1] END |
  REMOVE r.lease_run, r.lease_until, r.taken_at, r.waiting_for, r.leased_pair_hash, r.leased_other_pair_hash,
         r.ordinary_credit)
RETURN r.fqn AS fqn, r.status AS status, credit
"""

_Text = tuple[str, str]
_Pair = tuple[_Text, _Text]


def _groups(items: list[LeasedReview]) -> dict[_Pair, list[dict[str, str]]]:
    groups: dict[_Pair, list[dict[str, str]]] = {}
    for item in items:
        if item.task != KNOWLEDGE_REVIEW_TASK_PAIR or REASON_SIMILAR_ENTRY not in item.reasons:
            continue
        if not (item.current_hash and item.other_entry_hash and item.other_entry_fqn):
            continue
        entry = (item.entry_fqn, item.current_hash)
        other = (item.other_entry_fqn, item.other_entry_hash)
        key = (entry, other) if entry <= other else (other, entry)
        groups.setdefault(key, []).append({
            "fqn": item.request_fqn, "entry": entry[0], "hash": entry[1], "other": other[0], "other_hash": other[1],
        })
    return groups


def _decisions(
    groups: dict[_Pair, list[dict[str, str]]], previous: list[dict[str, Any]], until: str,
) -> list[dict[str, str]]:
    by_fqn = {str(row["fqn"]): row for row in previous}
    decisions = []
    for group in groups.values():
        first, *rest = group
        prior = by_fqn[first["fqn"]]
        if prior["answered"]:
            decisions.extend(dict(row, status=REQUEST_OBSOLETE) for row in group)
        elif busy := prior["busy_until"]:
            decisions.extend(dict(row, status=REQUEST_PENDING, until=str(busy)) for row in group)
        else:
            decisions.append(dict(first, status=REQUEST_LEASED))
            decisions.extend(dict(row, status=REQUEST_PENDING, until=until) for row in rest)
    return decisions


async def admit(repo: Neo4jRepository, project_id: str, lease: Lease, stamp: str) -> None:
    """Reserve each distinct pair for this run, or close it if already answered."""
    groups = _groups(lease.items)
    if not groups:
        return
    async with repo.write_transaction(STATE_LABEL, "Branch", REQUEST_LABEL) as tx:
        await lock_project(tx, project_id, lease.run_id, stamp)
        await tx.query(_LOCK_LINE, line=lease.line_fqn)
        previous = await tx.query(
            _PREVIOUS, pairs=[group[0] for group in groups.values()], pid=project_id, line=lease.line_fqn,
            incarnation=lease.incarnation, task=KNOWLEDGE_REVIEW_TASK_PAIR, now=stamp,
            answered=REQUEST_ANSWERED, leased=REQUEST_LEASED,
        )
        written = await tx.query(
            _APPLY, rows=_decisions(groups, previous, lease.lease_until), run=lease.run_id, now=stamp,
            leased=REQUEST_LEASED, obsolete=REQUEST_OBSOLETE, pending=REQUEST_PENDING,
            reviewed=_REVIEWED, in_review=_IN_REVIEW,
        )
        rejected = [row for row in written if row["status"] != REQUEST_LEASED]
        await restore_credits(tx, project_id, rejected)
        if len(rejected) == len(lease.items):
            # Every reservation was rejected before handoff. This run can still lease its first batch.
            await tx.query(DROP_UNISSUED_RECEIPT, fqn=lease_receipt_fqn(project_id, lease.run_id, probes=False))
    checked = {row["fqn"] for group in groups.values() for row in group}
    admitted = {str(row["fqn"]) for row in written if row["status"] == REQUEST_LEASED}
    lease.items = [item for item in lease.items if item.request_fqn not in checked or item.request_fqn in admitted]
    lease.closed += sum(row["status"] == REQUEST_OBSOLETE for row in written)
