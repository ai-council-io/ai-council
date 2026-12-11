"""Periodic reclamation of review material nothing fetches into any more (5.M.3).

`ensure_material` stages a shallow clone at
``<clones>/review-material/<project_id>/<repo_id>`` and REUSES it across runs and
attempts on purpose — a fresh clone per attempt pays for the whole history again,
and the reviewer's posture is `disposable=False` because a sibling group of the
same wave has its cwd there. So unlike the task snapshot, this material is never
orphaned by a crash and no ``finally`` may remove it: **the only cleanup that can
be correct is a periodic age pass**, which is this workflow.

Mirrors `TaskSnapshotCleanupSweepWorkflow`: a thin single-activity sweep on a
Temporal schedule, no durable state, a crashed tick simply re-attempted by the
next one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.review_material import (
        sweep_stale_review_material,
    )


@dataclass
class ReviewMaterialCleanupSweepInput:
    """Input passed to every scheduled firing — static, no parameters today."""


@dataclass
class ReviewMaterialCleanupSweepOutput:
    """Sweep telemetry surfaced to operators via Temporal UI."""

    removed_count: int = 0


# One stat per staged repository plus an rmtree for each that ages out. Generous
# — a volume holding hundreds of clones still finishes well inside it.
_SWEEP_TIMEOUT = timedelta(minutes=10)

# Retry once: the activity is idempotent (a root already gone is skipped, and
# ages are re-read from the filesystem), so a transient FS hiccup is safe to
# repeat and a second failure is better left to the next scheduled tick.
_SWEEP_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(seconds=30),
)


# FAIL FAST on a replay mismatch (ADR-047 rule 4), rather than taking Temporal's
# default of retrying the workflow task forever. This is a FIXED-ID sweep: every
# firing runs under `review-material-cleanup-workflow`, so a zombie execution
# stuck re-attempting a nondeterministic task silently blocks every subsequent
# scheduled fire — the sweep stops, nothing says so, and the volume grows. The
# workflow holds no durable state, so failing is free: the next tick re-attempts
# the whole pass.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ReviewMaterialCleanupSweepWorkflow:
    """Periodic reclamation of stale review-material clones."""

    @workflow.run
    async def run(
        self, input: ReviewMaterialCleanupSweepInput,
    ) -> ReviewMaterialCleanupSweepOutput:
        # input currently unused; reserved for future filters.
        _ = input

        removed = await workflow.execute_activity(
            sweep_stale_review_material,
            start_to_close_timeout=_SWEEP_TIMEOUT,
            retry_policy=_SWEEP_RETRY,
        )
        workflow.logger.info(
            "Review-material cleanup sweep removed %d stale root(s) and expired "
            "reviewer checkout(s)", removed,
        )
        return ReviewMaterialCleanupSweepOutput(removed_count=removed)
