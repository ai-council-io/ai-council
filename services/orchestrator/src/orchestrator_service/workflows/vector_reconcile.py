"""The scheduled vector index reconcile (ADR-191): one activity, one pass over every collection.

Fails fast on a replay mismatch (ADR-047 rule 4): it fires into a fixed workflow id on a schedule,
holds no durable state — the next tick re-runs the whole pass — and a zombie retrying a
nondeterministic task forever would stop every later firing without a word.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.vector_reconcile import (
        VECTOR_RECONCILE_BUDGET_S,
        VECTOR_RECONCILE_HEARTBEAT_S,
        VectorReconcileResult,
        reconcile_vector_index,
    )


#: The schedule the reconcile runs under; its workflow id is ``<id>-workflow``.
VECTOR_INDEX_RECONCILE_SCHEDULE_ID = "vector-index-reconcile"


@dataclass
class VectorIndexReconcileInput:
    """Input passed to every scheduled firing — static, no parameters today."""


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class VectorIndexReconcileWorkflow:
    """Hold every stored vector against the node it names, remove what names nothing, report."""

    @workflow.run
    async def run(self, inp: VectorIndexReconcileInput) -> VectorReconcileResult:
        _ = inp
        return await workflow.execute_activity(
            reconcile_vector_index,
            start_to_close_timeout=timedelta(seconds=VECTOR_RECONCILE_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=VECTOR_RECONCILE_HEARTBEAT_S),
            retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=60)),
        )
