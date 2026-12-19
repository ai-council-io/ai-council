"""Replay-safe leasing for an ordinary knowledge review or a calibration run."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    # Temporal resolves nested review item annotations when decoding the lease.
    from ai_council_shared.agent_job_contract import KnowledgeReviewItem as _KnowledgeReviewItem  # noqa: F401

    from orchestrator_service.activities.knowledge_review import (
        KNOWLEDGE_REVIEW_LEASE_BUDGET_S,
        KnowledgeReviewLease,
        lease_knowledge_review_probes,
        lease_knowledge_reviews,
    )

if TYPE_CHECKING:
    from temporalio.common import RetryPolicy

_LEASE_TIMEOUT = timedelta(seconds=KNOWLEDGE_REVIEW_LEASE_BUDGET_S)
CALIBRATION_FALLBACK_PATCH = "knowledge-review-calibration-fallback"


async def lease_for_run(
    args: list[object], *, probes: bool, retry_policy: RetryPolicy,
) -> tuple[bool, KnowledgeReviewLease]:
    if not probes:
        return False, await _lease_ordinary(args, retry_policy)
    calibration = await workflow.execute_activity(
        lease_knowledge_review_probes, args=args, start_to_close_timeout=_LEASE_TIMEOUT, retry_policy=retry_policy,
    )
    if calibration.items or not calibration.budget_left or not workflow.patched(CALIBRATION_FALLBACK_PATCH):
        return True, calibration
    # A capped calibration may own the only dispatch slot. Let that run do ordinary work.
    ordinary = await _lease_ordinary(args, retry_policy)
    return False, replace(ordinary, closed=ordinary.closed + calibration.closed)


async def _lease_ordinary(args: list[object], retry_policy: RetryPolicy) -> KnowledgeReviewLease:
    return await workflow.execute_activity(
        lease_knowledge_reviews, args=args, start_to_close_timeout=_LEASE_TIMEOUT, retry_policy=retry_policy,
    )
