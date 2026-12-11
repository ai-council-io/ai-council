"""Temporal workflow for ``project_main_poll`` sweep (T1.8.b, ADR-024).

A Temporal Schedule (T1.8.c, 5-min interval) fires ``ProjectMainPollSweepWorkflow``
which iterates every forge-origin project, asks forge-service whether the
default branch has advanced, and triggers hot re-analysis when it has.

One workflow iterates N projects instead of N per-project workflows because:

* The schedule surface is one entry, not N — easier to observe, pause, and
  maintain lifecycle on project create/delete.
* Per-project state (``last_polled_sha``) already lives in Postgres (T1.8.a
  knowledge entry), so iterating in-workflow is the simplest consumer.
* Temporal history stays small — one sweep per schedule fire, with
  per-project activity results rolled up into the output.

Observation vs. baseline
------------------------

``PollSince`` with empty ``since_sha`` returns the current tip only (see
``GitLab adapter poll semantics`` knowledge note). First-time baseline
advances the watermark WITHOUT triggering analysis — batch analysis (ADR-027
nightly) owns the initial indexing. Subsequent sweeps with a non-empty
watermark trigger ``AnalyzeProjectWorkflow`` via child-workflow when the
branch actually moved.

Error isolation
---------------

Per-project failures are absorbed by ``poll_project_commits`` (forge
outage) and by a workflow-level ``try/except`` around the analysis trigger.
The sweep always drains the project list — a single poisoned project can
never block the others.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.analysis_queue import enqueue_analysis
    from orchestrator_service.activities.project_poll import (
        ForgeProjectToPoll,
        PollResult,
        RepoToPoll,
        list_forge_projects_for_poll,
        poll_repository_commits,
        set_project_watermark,
        set_repository_watermark,
    )
    from orchestrator_service.activities.update_progress import create_analysis_job
    from orchestrator_service.analysis_request import AnalysisRequestSpec


# Retry policy for state-service calls — these own the source of truth for
# the sweep so the workflow actively retries transient failures.
_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
# Retry policy for forge polling — the activity already swallows transport
# failures, so retries here only guard against Temporal-side transient
# issues (worker crash between dispatch and response).
_POLL_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_attempts=2,
)


@dataclass
class ProjectMainPollSweepInput:
    """Input — reserved for future fields (e.g. per-run project allowlist)."""


@dataclass
class ProjectMainPollSweepOutput:
    """Result of one sweep run."""

    # Total forge-origin projects considered after listing.
    projects_considered: int = 0
    # Projects where ``has_new_commits`` came back True.
    projects_with_new_commits: int = 0
    # Projects where we advanced the watermark (baselines + new commits).
    watermarks_advanced: int = 0
    # Projects where we started an ``AnalyzeProjectWorkflow`` child.
    analyses_triggered: int = 0
    # Project IDs whose poll or watermark write failed this sweep. The
    # sweep-level output ignores them for retry but records the IDs so
    # operators notice chronic offenders in the Temporal UI.
    failed_project_ids: list[str] = field(default_factory=list)
    # "<repository_id>: <reason>" for every repo the forge could not be ASKED
    # about. Separate from the id list because the id sends an operator
    # looking and the reason tells them who fixes it — an expired owner token
    # is the owner's to reconnect, a dead forge-service is ours.
    poll_failures: list[str] = field(default_factory=list)
    # Repositories the LISTING held back because their commit-poll backoff has
    # not expired (migration 063). Counted here so a quiet sweep can be read: a
    # project whose every repository is waiting out a forge refusal otherwise
    # produces exactly the counters of a project nobody pushed to — the same
    # conflation `poll_failures` exists to end for the repositories that WERE
    # asked. Never an error: backing off is the mechanism working.
    #
    # A defaulted field on an output dataclass is an ARGS change, not a command
    # change, so it needs no `workflow.patched` (ADR-047 rule 5) — and this whole
    # feature was placed in the two activities for that reason.
    repositories_backed_off: int = 0
    # Projects left alone because their row switches scheduled analysis off
    # (``settings.scheduled_analysis.enabled``, ADR-222): not polled, so no
    # push-triggered analysis and no branch pass of its own rewrite a frozen
    # reference. Named here and not logged: the sweep fires every five minutes.
    paused_project_ids: list[str] = field(default_factory=list)


def _to_poll(
    projects: list[ForgeProjectToPoll], output: ProjectMainPollSweepOutput,
) -> list[ForgeProjectToPoll]:
    """The roster without the paused projects, which ``output`` names instead.

    No in-flight history can hold a paused row: the listing carried no switch
    before, and a row decoded without it reads as scheduled — so the skip is
    unreachable on replay and needs no patch (ADR-047 rule 1, the input-gated
    pattern, the same reasoning as an empty ``repos_to_poll``).
    """
    output.paused_project_ids = [p.project_id for p in projects if not p.scheduled_analysis]
    return [p for p in projects if p.scheduled_analysis]


# Fail-fast on nondeterministic replay (deploy over an in-flight sweep):
# the schedule uses a FIXED workflow id, so a sweep stuck in infinite
# workflow-task retry would block every subsequent fire — a silent polling
# outage. Sweeps are stateless and idempotent (watermark-driven); failing
# one loses nothing, the next fire redoes the work on the new code.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ProjectMainPollSweepWorkflow:
    """Once-per-schedule sweep across every pollable project."""

    @workflow.run
    async def run(
        self,
        inp: ProjectMainPollSweepInput,
    ) -> ProjectMainPollSweepOutput:
        _ = inp  # reserved for future per-run options

        output = ProjectMainPollSweepOutput()

        projects: list[ForgeProjectToPoll] = await workflow.execute_activity(
            list_forge_projects_for_poll,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
        output.projects_considered = len(projects)
        output.repositories_backed_off = sum(p.repos_backed_off for p in projects)

        for project in _to_poll(projects, output):
            if not project.repos_to_poll:
                # Every repository of this project is waiting out its forge
                # backoff (migration 063). It is in the roster so the count above
                # is complete; there is nothing to ask. No in-flight history can
                # hold such a row — the listing never produced one before this
                # change — so this branch is unreachable on replay and needs no
                # patch (ADR-047 rule 1, the input-gated pattern).
                continue
            try:
                await self._sweep_one(project, output)
            except Exception as exc:  # noqa: BLE001 — sweep-level isolation
                # ActivityError / RuntimeError from downstream — never a
                # reason to abort the remaining projects. Record and move on.
                workflow.logger.error(
                    "Sweep: project %s aborted with %r",
                    project.project_id,
                    exc,
                )
                output.failed_project_ids.append(project.project_id)
        return output

    async def _sweep_one(
        self,
        project: ForgeProjectToPoll,
        output: ProjectMainPollSweepOutput,
    ) -> None:
        """Poll every forge repository of one project (ADR-046, M3.1).

        Any NON-BASELINE repo moving triggers ONE re-analysis of the whole
        project (analysis is shared across repos — deduplicated per sweep);
        watermarks advance per-repo AFTER the trigger so a crash between
        poll and trigger retries on the next sweep. Baseline repos (empty
        watermark) advance without triggering — nightly batch owns the
        initial indexing (ADR-027).
        """
        moved: list[tuple[RepoToPoll, str]] = []
        baselines: list[tuple[RepoToPoll, str]] = []
        unreachable: list[str] = []
        for repo in project.repos_to_poll:
            poll: PollResult = await workflow.execute_activity(
                poll_repository_commits,
                args=[project.owner_id, project.project_id, repo],
                start_to_close_timeout=timedelta(seconds=45),
                retry_policy=_POLL_RETRY,
            )
            if poll.unreachable_reason:
                # NOT the same as "no new commits": nobody could ask. Falling
                # through to the skip below would count this project as quiet
                # and let its pushes stop triggering analysis in silence.
                unreachable.append(
                    f"{repo.repository_id}: {poll.unreachable_reason}",
                )
                continue
            if not poll.has_new_commits or not poll.new_head_sha:
                continue
            if repo.last_polled_sha:
                moved.append((repo, poll.new_head_sha))
            else:
                baselines.append((repo, poll.new_head_sha))

        if unreachable:
            output.poll_failures.extend(unreachable)
            if project.project_id not in output.failed_project_ids:
                output.failed_project_ids.append(project.project_id)

        if moved or baselines:
            # Preserve the historical counter semantics: any repo returning
            # commits (baseline tip included) marks the project as "moved".
            output.projects_with_new_commits += 1
        if moved:
            first_repo, first_sha = moved[0]
            try:
                # The job id lands in this workflow's history, so an activity
                # retry re-uses it rather than creating a second job.
                job_id = await workflow.execute_activity(
                    create_analysis_job,
                    project.project_id,
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=_POLL_RETRY,
                )
                # Fire-and-forget: the sweep is short-lived, the analysis can
                # take many minutes. The project's queue serialises it against
                # any other analysis of the same project.
                await workflow.execute_activity(
                    enqueue_analysis,
                    AnalysisRequestSpec(
                        project_id=project.project_id,
                        job_id=job_id,
                        # Stable key: re-observing the same head is the same
                        # trigger, not a new request — it collapses, exactly as
                        # the old ``poll-reanalyze-<sha8>`` workflow id did.
                        request_key=f"poll-{first_sha[:8]}",
                        # ADR-027 / T11.2: push-to-main triggers the HOT
                        # pipeline; the nightly batch refreshes quality layers.
                        mode="hot",
                        commit_sha=first_sha,
                    ),
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=_POLL_RETRY,
                )
                output.analyses_triggered += 1
            except Exception as exc:  # noqa: BLE001 — per-project isolation
                workflow.logger.error(
                    "Sweep: failed to enqueue analysis for %s: %s",
                    project.project_id,
                    exc,
                )
                output.failed_project_ids.append(project.project_id)
                return

        # Advance watermarks AFTER the trigger (moved repos) and for
        # baselines unconditionally. The legacy project-level watermark
        # mirrors the FIRST repository until M8.1 so not-yet-migrated
        # readers (nightly dedup until M3.2, UI) keep moving.
        for repo, sha in moved + baselines:
            updated = await workflow.execute_activity(
                set_repository_watermark,
                args=[repo.repository_id, sha],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=_STATE_RETRY,
            )
            if updated:
                output.watermarks_advanced += 1
            else:
                workflow.logger.info(
                    "Sweep: watermark write no-op for repo %s of %s "
                    "(repository removed)",
                    repo.name, project.project_id,
                )
            if repo.is_first:
                await workflow.execute_activity(
                    set_project_watermark,
                    args=[project.project_id, sha],
                    start_to_close_timeout=timedelta(seconds=15),
                    retry_policy=_STATE_RETRY,
                )
