"""Temporal workflow for the nightly full-analysis sweep.

A daily Temporal Schedule (midnight UTC, wired in ``main.py``) fires
``NightlyAnalysisSweepWorkflow``, which re-runs the FULL analysis pipeline
(every layer, ``mode="full"``) over EVERY project in the system — forge and
local alike, including projects created after the schedule was set up (the
roster is listed fresh on every fire).

Bounded concurrency
-------------------

Analyses of ONE project are serialised by that project's ``AnalysisQueueWorkflow``
(ADR-052). A queue cannot bound concurrency ACROSS projects, so the sweep keeps
its own global cap: at most ``_MAX_CONCURRENT_ANALYSES`` projects are analysed at
a time. The cap is enforced by holding the semaphore slot for the whole analysis
— ``enqueue_and_await_analysis`` blocks until the job row is terminal — exactly
as awaiting a child workflow used to. A plain ``asyncio.Semaphore`` gate over
``asyncio.gather`` is replay-safe: the Temporal event loop is single-threaded and
deterministic, and activity-completion order is recorded in history and replayed
identically.

That cap matters for correctness, not just load: those concurrent analyses belong
to different projects but often to the SAME forge user, and they mint that user's
GitLab credential. See ``forge_service.refreshing_token.RefreshingOAuthTokenProvider.mint_push_token``.

Error isolation
---------------

Per-project failures are absorbed so one poisoned project can never abort the
sweep — its id lands in ``failed_project_ids`` and the remaining projects drain.
A same-day re-fire is benign: the queue dedups on the ``nightly-<day>``
request key, so the project is not analysed twice.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.analysis_queue import (
        enqueue_and_await_analysis,
    )
    from orchestrator_service.activities.project_poll import (
        ProjectToAnalyze,
        list_all_projects_for_analysis,
    )
    from orchestrator_service.activities.update_progress import create_analysis_job
    from orchestrator_service.analysis_request import AnalysisRequestSpec


# How many project analyses run at once. Small on purpose: a full analysis is
# heavy (clone + every layer over the whole tree), so a wide fan-out would swamp
# the analysis workers / Neo4j / Qdrant at midnight — and would make several
# projects of the same owner mint that owner's forge token concurrently.
# Blocking on each analysis keeps exactly this many in flight.
_MAX_CONCURRENT_ANALYSES = 3

# A full analysis of a whole tree can legitimately run long; the awaiting
# activity must outlive the queue's own 6h child ceiling.
_AWAIT_ANALYSIS_TIMEOUT = timedelta(hours=6, minutes=30)
_AWAIT_HEARTBEAT_TIMEOUT = timedelta(minutes=2)

# Retry policy for the project-listing state-service call — it is the source of
# truth for the sweep, so actively retry transient failures.
_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
# The awaiting activity is idempotent (it short-circuits on a terminal job and
# the queue dedups the request key), so a worker restart may safely retry it.
_AWAIT_RETRY = RetryPolicy(maximum_attempts=3)


@dataclass
class NightlyAnalysisSweepInput:
    """Input — no knobs; the sweep always full-analyses every project."""


@dataclass
class NightlyAnalysisSweepOutput:
    """Result of one nightly full-analysis sweep run."""

    # Total projects listed this fire (forge + local).
    projects_considered: int = 0
    # Projects whose full analysis child ran to completion.
    analyses_completed: int = 0
    # Project ids whose analysis failed this sweep — recorded (not retried at
    # the sweep level) so operators can spot chronic offenders in the Temporal
    # UI without one bad project aborting the rest.
    failed_project_ids: list[str] = field(default_factory=list)
    # Project ids left alone because their row switches scheduled analysis off
    # (``settings.scheduled_analysis.enabled``). Listed, not analysed: a frozen
    # reference stays exactly as it is, and the sweep says which ones it skipped.
    paused_project_ids: list[str] = field(default_factory=list)


def _say_outcome(output: NightlyAnalysisSweepOutput) -> None:
    """The sweep's outcome as a PROPORTION, said once at the end.

    Per-project failures are already logged where they happen, but a sweep over 27
    projects scatters them through an hour of unrelated lines, and the workflow itself
    finishes ``Completed`` whether none failed or a third did. An operator asking "did
    last night go well?" has to reconstruct the answer from the pieces, and in practice
    nobody does: one project failed two nights running before anyone noticed, and the
    only durable record was ``failed_project_ids`` inside a result no one reads
    (found by sessions f2 and 0d).

    Same shape as the coverage line on the knowledge rebind, and for the same reason:
    "23 analyses completed" reads like success until you also know there were 27. A paused
    project is named beside the count for the same reason: "1 of 2 completed" with nothing else
    reads as a project that went missing.
    """
    paused = (
        f"; {len(output.paused_project_ids)} paused — {', '.join(output.paused_project_ids)}"
        if output.paused_project_ids else ""
    )
    if output.failed_project_ids:
        workflow.logger.warning(
            "Nightly analysis finished: %d of %d projects completed, %d failed — %s%s",
            output.analyses_completed,
            output.projects_considered,
            len(output.failed_project_ids),
            ", ".join(output.failed_project_ids),
            paused,
        )
    else:
        workflow.logger.info(
            "Nightly analysis finished: %d of %d projects completed%s",
            output.analyses_completed, output.projects_considered, paused,
        )


# Fail-fast on nondeterministic replay — same reasoning as
# ``ProjectMainPollSweepWorkflow``: the sweep is disposable (child analyses
# run with ABANDON and survive it; the next night redoes the roster), while
# an infinite workflow-task retry would burn resources silently for days.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class NightlyAnalysisSweepWorkflow:
    """Once-per-night sweep: full-analyse every project, N at a time."""

    @workflow.run
    async def run(
        self, inp: NightlyAnalysisSweepInput,
    ) -> NightlyAnalysisSweepOutput:
        _ = inp  # no per-run options today

        output = NightlyAnalysisSweepOutput()

        projects: list[ProjectToAnalyze] = await workflow.execute_activity(
            list_all_projects_for_analysis,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
        output.projects_considered = len(projects)

        # Bounded worker pool: at most _MAX_CONCURRENT_ANALYSES children awaited
        # at once. A finished child releases the semaphore → the next project
        # starts, keeping the pipeline saturated without a burst.
        semaphore = asyncio.Semaphore(_MAX_CONCURRENT_ANALYSES)
        # One analysis per project per day; ``workflow.now()`` is replay-safe.
        day = workflow.now().strftime("%Y%m%d")

        async def _run_one(project: ProjectToAnalyze) -> None:
            async with semaphore:
                await self._analyse_one(project, day, output)

        output.paused_project_ids = [p.project_id for p in projects if not p.scheduled_analysis]
        await asyncio.gather(*(_run_one(p) for p in projects if p.scheduled_analysis))
        _say_outcome(output)
        return output

    async def _analyse_one(
        self,
        project: ProjectToAnalyze,
        day: str,
        output: NightlyAnalysisSweepOutput,
    ) -> None:
        try:
            # Create the job FIRST, in its own activity: the id then lives in
            # this workflow's history, so a retry of the awaiting activity below
            # re-attaches to the same analysis instead of starting a second one.
            job_id = await workflow.execute_activity(
                create_analysis_job,
                project.project_id,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=_STATE_RETRY,
            )
            spec = AnalysisRequestSpec(
                project_id=project.project_id,
                job_id=job_id,
                # Stable key: a same-day re-fire of THIS scheduled trigger is a
                # duplicate and collapses. User-initiated runs pass their unique
                # job id instead, so they never collapse into each other.
                request_key=f"nightly-{day}",
                mode="full",
            )
            # Blocks until the analysis is terminal, holding the caller's
            # semaphore slot — that is what preserves the global concurrency cap
            # now that the analysis runs under the project's queue rather than
            # as this sweep's child.
            outcome = await workflow.execute_activity(
                enqueue_and_await_analysis,
                spec,
                start_to_close_timeout=_AWAIT_ANALYSIS_TIMEOUT,
                heartbeat_timeout=_AWAIT_HEARTBEAT_TIMEOUT,
                retry_policy=_AWAIT_RETRY,
            )
        except Exception as exc:  # noqa: BLE001 — sweep-level isolation
            workflow.logger.error(
                "Nightly analysis: project %s failed with %r",
                project.project_id,
                exc,
            )
            output.failed_project_ids.append(project.project_id)
            return

        # Mutating shared state is safe: the Temporal event loop is
        # single-threaded and cooperative — no await between read and write.
        if outcome == "completed":
            output.analyses_completed += 1
        elif outcome == "cancelled":
            workflow.logger.info(
                "Nightly analysis: project %s was cancelled", project.project_id,
            )
        else:
            workflow.logger.error(
                "Nightly analysis: project %s finished as %s",
                project.project_id, outcome,
            )
            output.failed_project_ids.append(project.project_id)
