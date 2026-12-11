"""The scheduled knowledge-review sweep (ADR-195, KC-2.3): one activity, one pass over every project.

Fails fast on a replay mismatch (ADR-047 rule 4): it fires into a fixed workflow id on a schedule,
holds no durable state — the next tick re-runs the whole pass, and requests are keyed by the state
they describe, so a repeated pass raises nothing twice — and a zombie retrying a nondeterministic task
forever would stop every later firing without a word.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.claim_review_sweep import (
        CLAIM_REVIEW_SWEEP_BUDGET_S,
        CLAIM_REVIEW_SWEEP_HEARTBEAT_S,
        ClaimReviewSweepResult,
        sweep_claim_reviews,
    )


@dataclass
class ClaimReviewSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ClaimReviewSweepWorkflow:
    """Raise a knowledge-review request for every state that moved since it was checked."""

    @workflow.run
    async def run(self, inp: ClaimReviewSweepInput) -> ClaimReviewSweepResult:
        _ = inp
        return await workflow.execute_activity(
            sweep_claim_reviews,
            start_to_close_timeout=timedelta(seconds=CLAIM_REVIEW_SWEEP_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=CLAIM_REVIEW_SWEEP_HEARTBEAT_S),
            retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=60)),
        )
