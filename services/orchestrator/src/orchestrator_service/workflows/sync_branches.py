"""On-demand branch sweep (ADR-061, B1.5.b).

The third trigger for the branch graph, and the only one a human drives. The
other two ride existing work — the analysis workflow's step 2.6b sweeps a whole
project, ``register_task_branch`` records one branch as a task is created. This
one exists because neither answers the question the branches screen asks: *is
Council's picture of my repositories still true right now?* Waiting for the next
analysis to find out makes the answer unverifiable.

Two activities, no cleverness. Resolving the repository set is its own activity
rather than something the RPC handler does up front: a set read when the request
arrives describes a project that may have changed by the time the sweep runs
(the 2026-07-09 incident, see ``resolve_analyze_input``).

The workflow is deliberately short-lived and its id deterministic, so a second
click while one sweep is in flight attaches to that sweep instead of starting a
rival one. Two concurrent sweeps of the same project would race each other's
writes, and the loser's report — assembled from a clone read seconds earlier —
would be the one that stuck.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError, TimeoutType
from temporalio.exceptions import TimeoutError as TemporalTimeoutError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.analysis_contract import (
        ANALYSIS_WORKER_QUEUE,
        BranchOverlayInput,
    )
    from ai_council_shared.overlays import branch_overlay_key, overlay_project_id

    from orchestrator_service.activities.branch_sync_runs import (
        TRIGGER_MANUAL,
        BranchSyncRunReport,
        record_branch_sync_run,
    )
    from orchestrator_service.activities.sync_branches import (
        REFRESH_TIMEOUT,
        SWEEP_HEARTBEAT,
        SWEEP_TIMEOUT,
        BranchSyncResult,
        OverlayPlan,
        OverlaySkip,
        RepoToSync,
        cleanup_branch_export,
        export_branch_tree,
        plan_overlay_recompute,
        plan_overlay_recompute_v2,
        refresh_branch_refs,
        refresh_branch_refs_v2,
        resolve_repos_to_sync,
        sync_project_branches,
    )
    from orchestrator_service.activities.version_edges import version_project_edges
    from orchestrator_service.failure_messages import human_reason


#: Patch id gating the per-branch edge versioning added to the recompute (AM-9.2, ADR-064;
#: ADR-047 rule 1 — a command-sequence change is gated AT INTRODUCTION, not once it breaks).
_EDGE_VERSIONING_PATCH = "branch-edge-versioning"

#: Patch id gating the journal row a FAILED pass writes (2026-09-16). Before it, a step the whole
#: pass depends on — resolve, refresh, sweep — failed the workflow before `_journal`, and a failed
#: overlay plan did the same after the sweep; so every history recorded before this change ends at
#: the failure with no journal command after it. `sync_branches_failed_pass.json` and
#: `sync_branches_failed_plan.json` are those histories, and they keep replaying only while the new
#: commands stay behind this patch.
_JOURNAL_FAILED_PASS_PATCH = "branch-sync-journal-failed-pass"

#: Patch id gating the ref refresh that NAMES the forges it could not read (defect E,
#: 2026-09-23). The v2 activity is a different activity TYPE, which is a command change, so a
#: pass recorded before it must keep scheduling `refresh_branch_refs` on replay;
#: `sync_branches_ok.json` is that history and `sync_branches_refresh_reports.json` the new one.
_REFRESH_REPORTS_PATCH = "branch-sync-refresh-reports"

#: What a failed pass cost, said the same way for every step that can end one.
_NOT_UP_TO_DATE = "so this pass did not bring the project's branches up to date"

def failed_pass_reason(
    step: str,
    budget: timedelta,
    exc: BaseException,
    *,
    heartbeat: timedelta | None = None,
) -> str:
    """The sentence a pass that died at ``step`` leaves on Admin → Branch Sweeps.

    A step that ran out of its allowance is reported as exactly that, with the allowance that ran
    out: Temporal's own words ("activity StartToClose timeout") name the mechanism, not the fact a
    reader acts on. Any other failure keeps the words the step raised, which are already the only
    sentence worth reading.

    Measured 2026-09-16 on the development stand, seven days of
    ``sum by (activityType) (increase(activity_timeout{workflowType="SyncBranchesWorkflow",
    timeout_type="StartToClose"}[7d]))``: ``sync_project_branches`` 166, ``refresh_branch_refs`` 9.
    Two steps ran out of two different allowances, which is why the allowance is a parameter.

    A step that went SILENT past its heartbeat window is a third fact, and it names what the step
    was last on — the details of its last heartbeat, which are the pass's only progress report.
    Production 2026-09-25 (ADR-168): 72 of 76 passes of big-crm died this way, and the
    journal said "activity Heartbeat timeout" while the last beat held the answer — ``content
    merges: 1 of 239 targets (acme-develop)``. ``heartbeat`` is the window the step was given.
    """
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, TemporalTimeoutError):
            if cause.type == TimeoutType.START_TO_CLOSE:
                return (
                    f"{step} did not finish within {_allowance(budget)} and was stopped, "
                    f"{_NOT_UP_TO_DATE}"
                )
            if cause.type == TimeoutType.HEARTBEAT:
                window = f" for {_allowance(heartbeat)}" if heartbeat else ""
                last = _last_beat(cause)
                where = f' while on "{last}"' if last else " before it said what it was on"
                return f"{step} went silent{window}{where} and was stopped, {_NOT_UP_TO_DATE}"
        cause = cause.__cause__
    return f"{step} failed, {_NOT_UP_TO_DATE}: {human_reason(exc)}"


def _last_beat(timeout: TemporalTimeoutError) -> str:
    """What the step said it was on in its last heartbeat; empty when it never beat."""
    details = timeout.last_heartbeat_details
    return str(details[0]).strip() if details else ""


def _allowance(budget: timedelta) -> str:
    """``30 minutes``, ``10 minutes``, ``30 seconds`` — the unit a person would say it in."""
    seconds = int(budget.total_seconds())
    if seconds >= 60 and seconds % 60 == 0:  # noqa: PLR2004 — a minute
        count, unit = seconds // 60, "minute"
    else:
        count, unit = seconds, "second"
    return f"{count} {unit}{'' if count == 1 else 's'}"


@dataclass
class SyncBranchesInput:
    project_id: str
    #: Whoever pressed the button. Only a fallback — merge requests are listed
    #: under the project owner's forge identity (ADR-024 §3).
    user_id: str = ""
    #: What asked for this pass — "sweep", "analysis", or "manual" (audit AF-204). It travels
    #: into the journal, because a screen that cannot tell a scheduled pass from a human's
    #: click reports the click as system freshness. Defaults to the human case: a caller that
    #: does not say is the button, which is the only caller that predates the field.
    trigger: str = ""


#: One state-service round-trip.
_RESOLVE_TIMEOUT = timedelta(seconds=30)

#: One journal row. Short on purpose: the work is already done and the row is
#: best-effort, so a slow state-service must not hold the sweep open.
_JOURNAL_TIMEOUT = timedelta(seconds=30)

#: The sweep's own allowance, defined with the activity so this workflow and the
#: analysis pipeline cannot drift apart (``activities.sync_branches``).
_SWEEP_TIMEOUT = SWEEP_TIMEOUT

#: How long the sweep may go silent before Temporal calls the worker dead — defined with the
#: activity, which is what decides how often it can speak.
_SWEEP_HEARTBEAT = SWEEP_HEARTBEAT

#: One network fetch per repository — the allowance lives with the activity, whose
#: state-service read derives its deadline from the same number.
_REFRESH_TIMEOUT = REFRESH_TIMEOUT

#: Two git diffs per stale branch, against a clone already on disk.
_PLAN_TIMEOUT = timedelta(minutes=5)

#: ``git archive`` of one branch's tree onto the shared volume.
_EXPORT_TIMEOUT = timedelta(minutes=10)

#: One branch's incremental analysis. Generous: the first pass for a branch that
#: never had an overlay is a full one (see ``plan_overlay_recompute``).
_RECOMPUTE_TIMEOUT = timedelta(minutes=30)

#: Name-only, because the activity is registered by analysis-worker and importing
#: it here would pull that service's dependencies into the orchestrator.
_RUN_BRANCH_OVERLAY_ANALYSIS = "run_branch_overlay_analysis"


#: Patch id for asking the planner which stale overlays it DECLINED (ADR-107).
#:
#: Gated because it swaps one activity type for another, which is a command change. The old
#: activity stays registered and delegating, so a history recorded before this replays against
#: its own sequence.
_OVERLAY_SKIPS_PATCH = "branch-sync-overlay-skips"


def _overlay_input(project_id: str, plan: OverlayPlan, export_path: str) -> BranchOverlayInput:
    """What the worker needs to rebuild *plan*'s overlay from the tree at *export_path*."""
    return BranchOverlayInput(
        tree_path=export_path,
        project_id=project_id,
        overlay_id=overlay_project_id(
            project_id,
            branch_overlay_key(plan.repo_id, plan.branch),
        ),
        repo_id=plan.repo_id,
        branch=plan.branch,
        tip_sha=plan.tip,
        # Empty in every plan written since contract 3: the lists are in `paths_file`.
        rescan=plan.rescan,
        keep=plan.keep,
        paths_file=plan.paths_file,
        # The base this overlay was measured against. Stamped with
        # the watermark so the NEXT sweep can see a base that moved:
        # without it staleness had one axis and an overlay measured
        # against a long-gone base looked current forever (AF-66).
        # It is also the field whose arrival, as an eleventh
        # POSITIONAL argument, broke a worker one deploy behind —
        # audit AF-205, and the reason this is one object now.
        base_sha=plan.base_tip,
        base_branch=plan.base_branch,
    )


# Fail-fast on nondeterminism, deliberately (ADR-047 rule 4). The id is FIXED
# (``branch-sync-<project>``) and the pass is idempotent — it re-derives everything from the
# clone and the graph, and the next schedule fire runs it again. A replay that retried its
# task forever would hold that id and silently absorb every later fire and every click of
# the button; a loud failure costs one pass. Declaring it adds no command, so no history
# recorded without it can disagree.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class SyncBranchesWorkflow:
    @workflow.run
    async def run(self, inp: SyncBranchesInput) -> BranchSyncResult:
        started_at = workflow.now().isoformat()
        # Every step below is dispatched HERE rather than through a helper that takes the
        # activity: `test_branch_activities_registered` reads the first argument of
        # `execute_activity` to check the worker registers it, and an activity handed to a
        # wrapper reaches that walk as the wrapper's parameter name. Measured 2026-09-16 — the
        # guard went red naming `activity`, and the three real ones stopped being checked at all.
        try:
            resolved = await workflow.execute_activity(
                resolve_repos_to_sync,
                args=[inp.project_id, inp.user_id],
                start_to_close_timeout=_RESOLVE_TIMEOUT,
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except Exception as exc:
            failure = await self._journal_failed_pass(
                inp, started_at, "resolving the project's repositories", _RESOLVE_TIMEOUT, exc,
            )
            raise failure from exc

        if resolved.problem or resolved.nothing_to_sweep:
            # Reported, not logged. A sweep of zero repositories otherwise
            # answers with zeros everywhere — indistinguishable from a clean
            # sweep of a tidy project, which is the exact confusion the phase's
            # refusal rule exists to prevent.
            #
            # Two DIFFERENT facts, and they no longer share one channel (AF-255): a project
            # whose repositories carry no id is a defect and belongs in `errors`; a project
            # with no repositories at all has nothing to sweep, and saying so 98 times in a
            # failure list is how a real failure gets buried.
            refusal = BranchSyncResult(
                errors=[resolved.problem] if resolved.problem else [],
                nothing_to_sweep=resolved.nothing_to_sweep,
            )
            # Nothing ordered and nothing rebuilt: the pass never got as far as a stale
            # set, which is a different fact from ordering some and finishing none.
            await self._journal(inp, refusal, started_at, 0, 0)
            return refusal

        # Bring the refs up to date FIRST. The button answers "is Council's
        # picture still true right now?", and the clone is only refreshed by an
        # analysis — so without this, pressing it right after a push answers
        # confidently from a stale clone (seen live 2026-08-02). Refs only, no
        # checkout: the working tree belongs to whatever analysis is running.
        #
        # Gated at introduction (ADR-047): this adds a command to a live
        # sequence, and a sweep already in flight was recorded without it.
        #
        # What the refresh could NOT read is carried to the row (defect E): the sweep below reads
        # the clone, so a repository whose forge did not answer is swept as Council last read it,
        # and a row saying `errors: []` about that pass read exactly like a fresh one.
        unread: list[str] = []
        if workflow.patched("branch-sync-refresh-refs"):
            try:
                if workflow.patched(_REFRESH_REPORTS_PATCH):
                    refreshed = await workflow.execute_activity(
                        refresh_branch_refs_v2,
                        args=[inp.project_id, resolved.owner_user_id],
                        start_to_close_timeout=_REFRESH_TIMEOUT,
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
                    unread = list(refreshed.unread)
                else:
                    await workflow.execute_activity(
                        refresh_branch_refs,
                        args=[inp.project_id, resolved.owner_user_id],
                        start_to_close_timeout=_REFRESH_TIMEOUT,
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
            except Exception as exc:
                failure = await self._journal_failed_pass(
                    inp, started_at, "fetching the repositories' branch refs",
                    _REFRESH_TIMEOUT, exc,
                )
                raise failure from exc

        # No retry: the sweep already isolates failures per repository, and a
        # second full pass would double the wall-clock a human is watching for
        # repositories that already reported.
        try:
            swept = await workflow.execute_activity(
                sync_project_branches,
                args=[inp.project_id, resolved.repos, None, resolved.owner_user_id],
                start_to_close_timeout=_SWEEP_TIMEOUT,
                # Without this the beats the activity emits change nothing: a worker that dies
                # is declared dead only when the thirty-minute budget expires. Not a command,
                # so no recorded history disagrees with it (ADR-047 rule 5).
                heartbeat_timeout=_SWEEP_HEARTBEAT,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        except Exception as exc:
            failure = await self._journal_failed_pass(
                inp, started_at, "the branch sweep", _SWEEP_TIMEOUT, exc,
                heartbeat=_SWEEP_HEARTBEAT,
            )
            raise failure from exc

        # Not a command, so nothing a recorded history disagrees with (ADR-047 rule 5); and
        # before the recompute, so the row and the button's answer say it wherever they end.
        swept.errors.extend(unread)
        swept.overlays_rebuilt = await self._recompute_overlays(
            inp.project_id, resolved.repos, swept,
        )
        await self._journal(
            inp, swept, started_at,
            len(swept.stale_overlays), swept.overlays_rebuilt,
        )
        return swept

    async def _journal(
        self,
        inp: SyncBranchesInput,
        swept: BranchSyncResult,
        started_at: str,
        ordered_overlays: int,
        rebuilt_overlays: int,
    ) -> None:
        """Record what this pass did, whatever started it (audit AF-204).

        Written HERE rather than by the scheduled sweep, and that is the whole point: the
        sweep no longer waits for this workflow, so a number it does not collect has to be
        written by whoever measured it. It also means the button and the analysis-triggered
        refresh leave the same trace as the schedule — a screen that could only see the
        automatic pass would report a stale project as fresh the moment somebody clicked.

        Best-effort by construction. The graph is already written; losing the record is worth
        a log line, not a failed sweep, and the activity itself never raises.
        """
        await workflow.execute_activity(
            record_branch_sync_run,
            BranchSyncRunReport(
                project_id=inp.project_id,
                trigger=inp.trigger or TRIGGER_MANUAL,
                repos_synced=swept.repos_synced,
                branches_upserted=swept.branches_upserted,
                edges_written=swept.edges_written,
                marked_deleted=swept.marked_deleted,
                # What was ORDERED, beside what actually FINISHED (audit AF-256). A
                # recompute that failed is in `errors` and is still not subtracted from
                # `ordered` — hiding it would make a broken pass look like a smaller one —
                # so the gap between the two is what says a pass asked for ninety and
                # completed five. One number could only ever answer one of those.
                overlays_ordered=ordered_overlays,
                overlays_rebuilt=rebuilt_overlays,
                overlays_deferred=swept.overlays_deferred,
                overlays_dormant=swept.overlays_dormant,
                overlays_inactive=swept.overlays_inactive,
                # PROGRESS, not failure: a pass that inferred two thirds of a large
                # repository and wrote none of it still moved the cache forward, and the
                # next pass starts from there. One number would have to answer both
                # 'how far did it get' and 'is it done', and used to answer neither.
                branches_pending=swept.branches_pending,
                converged=swept.converged,
                # What the pass repaired and declined to conclude (ADR-167, ADR-168), carried as
                # measured: `None` stays `None`, so a pass that never reached a step does not read
                # as one that found nothing there. Arguments only — no command moved (ADR-047).
                anchors_readmitted=swept.anchors_readmitted,
                anchors_undecided=swept.anchors_undecided,
                deletions_deferred=swept.deletions_deferred,
                content_merges_unchecked=swept.content_merges_unchecked,
                refused=list(swept.refused),
                errors=list(swept.errors),
                nothing_to_sweep=swept.nothing_to_sweep,
                started_at=started_at,
                finished_at=workflow.now().isoformat(),
            ),
            start_to_close_timeout=_JOURNAL_TIMEOUT,
            retry_policy=RetryPolicy(maximum_attempts=2),
        )

    async def _journal_failed_pass(
        self,
        inp: SyncBranchesInput,
        started_at: str,
        step: str,
        budget: timedelta,
        exc: BaseException,
        *,
        heartbeat: timedelta | None = None,
    ) -> ApplicationError:
        """The row of a pass that did not happen: which step, its own allowance, nothing counted.

        The allowance handed here is the one the step was dispatched with three lines above, so
        the sentence names the allowance that actually ran out and cannot name a neighbour's; the
        real-timeout tests cut one of them and read the sentence back.

        Only on a history carrying :data:`_JOURNAL_FAILED_PASS_PATCH` — a failed pass recorded
        before it ends at the failure and has to replay that way. The workflow still FAILS after
        this: the row is written beside the failure, not instead of it, and
        ``WorkflowKeepsFailing`` counts exactly these runs.

        Returns the failure the caller raises — the SAME sentence, so whoever awaits the workflow
        reads what the journal says (ADR-168). Re-raising the step's own failure handed the button
        "Activity task failed" around "activity Heartbeat timeout", while the row beside it named
        the step. Raising a different exception adds no command, so no history disagrees with it
        (ADR-047 rule 5): a failed workflow ends in ``WorkflowExecutionFailed`` either way.

        What this does not do: survive a failure of the row itself. That is logged and dropped,
        because the pass's own failure is the one that must propagate.
        """
        reason = failed_pass_reason(step, budget, exc, heartbeat=heartbeat)
        if workflow.patched(_JOURNAL_FAILED_PASS_PATCH):
            try:
                await self._journal(inp, BranchSyncResult(errors=[reason]), started_at, 0, 0)
            except Exception:  # noqa: BLE001 — the pass's own failure is what propagates
                workflow.logger.warning(
                    "could not journal the failed branch sync pass of %s",
                    inp.project_id,
                    exc_info=True,
                )
        return ApplicationError(reason, non_retryable=True)

    async def _recompute_overlays(
        self, project_id: str, repos: list[RepoToSync], swept: BranchSyncResult,
    ) -> int:
        """Rebuild the overlays the sweep just made stale (ADR-061 B4.4).

        Runs AFTER the sweep and inside the same workflow, because the sweep is
        what moved the branches: the stale set is true at exactly this moment,
        and asking for it separately would race the next sweep.

        Failures are recorded, never raised. The sweep's own result is what a
        human is watching, and an overlay that missed a recompute is still
        marked stale — the next sweep orders it again. Failing the workflow here
        would turn a deferred refresh into a red branch screen.
        """
        if not swept.stale_overlays:
            return 0

        skipped: list[OverlaySkip] = []
        try:
            if workflow.patched(_OVERLAY_SKIPS_PATCH):
                planning = await workflow.execute_activity(
                    plan_overlay_recompute_v2,
                    args=[project_id, repos, swept.stale_overlays],
                    start_to_close_timeout=_PLAN_TIMEOUT,
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
                plans, skipped = planning.plans, planning.skipped
            else:
                plans = await workflow.execute_activity(
                    plan_overlay_recompute,
                    args=[project_id, repos, swept.stale_overlays],
                    start_to_close_timeout=_PLAN_TIMEOUT,
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
        except Exception as exc:  # noqa: BLE001 — recorded, as every rebuild failure below
            # The pass still reaches its row with the sweep's own numbers: the graph IS written,
            # and the ordered overlays stay stale for the next sweep to order again. Before the
            # patch a failed plan failed the whole pass, and a history recorded then must replay
            # that way.
            if not workflow.patched(_JOURNAL_FAILED_PASS_PATCH):
                raise
            swept.errors.append(
                f"planning the overlay rebuilds failed, so none was rebuilt this pass: "
                f"{human_reason(exc)}",
            )
            return 0

        rebuilt = 0
        for plan in plans:
            try:
                if await self._recompute_one(project_id, repos, plan):
                    rebuilt += 1
            except Exception as exc:  # noqa: BLE001 — per-branch isolation
                swept.errors.append(f"overlay {plan.branch}: {human_reason(exc)}")
                workflow.logger.warning(
                    "overlay recompute failed for %s", plan.branch,
                )
        # The denominator counts what COULD have been rebuilt, not everything the graph
        # called stale. A branch the planner declined — the base branch above all, which can
        # never leave the stale set by being rebuilt — is not a rebuild that failed, and
        # counting it as one made a healthy project read `0 of 1` every hour for ever.
        possible = len(swept.stale_overlays) - len(skipped)
        for skip in skipped:
            swept.errors.append(f"overlay {skip.branch} not rebuilt: {skip.reason}")
        if rebuilt < possible:
            # Said out loud rather than left to the journal alone. What remains after the
            # declared skips are the QUIET ways a rebuild goes missing: the branch vanished
            # between plan and export, or the export produced nothing.
            workflow.logger.info(
                "overlay recompute: %d of %d possible rebuilds finished (%d declined)",
                rebuilt, possible, len(skipped),
            )
        return rebuilt

    async def _recompute_one(
        self, project_id: str, repos: list[RepoToSync], plan: OverlayPlan,
    ) -> bool:
        """``True`` when this overlay was actually rebuilt.

        ``False`` is the quiet outcome the counters used to lose: nothing was exported, so
        nothing was analysed, and no exception was raised because there is nothing wrong with
        a branch that disappeared. It is not an error and it is not a rebuild.
        """
        export_path = await workflow.execute_activity(
            export_branch_tree,
            args=[project_id, repos, plan],
            start_to_close_timeout=_EXPORT_TIMEOUT,
            retry_policy=RetryPolicy(maximum_attempts=2),
        )
        if not export_path:
            # Nothing exported — the branch vanished between plan and export, or
            # git refused. Recomputing from an empty directory would describe a
            # branch that deleted every file.
            return False

        try:
            await workflow.execute_activity(
                _RUN_BRANCH_OVERLAY_ANALYSIS,
                _overlay_input(project_id, plan, export_path),
                task_queue=ANALYSIS_WORKER_QUEUE,
                start_to_close_timeout=_RECOMPUTE_TIMEOUT,
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            # The branch's own line of history (AM-9.2, ADR-064). A line is a
            # graph scope, and this branch's scope is the overlay that was just
            # rebuilt — so the same reconciliation the base line gets after an
            # analysis applies here, unchanged, to a different scope.
            #
            # ``full_scope=True`` is correct despite the recompute itself being
            # partial: only `rescan` was re-analysed, but the prune that follows
            # leaves the overlay holding exactly the branch's whole difference.
            # What is absent from it is genuinely no longer part of that
            # difference, so closing its interval states a fact rather than a
            # guess.
            if workflow.patched(_EDGE_VERSIONING_PATCH):
                try:
                    await workflow.execute_activity(
                        version_project_edges,
                        args=[project_id, True, plan.branch, plan.repo_id],
                        start_to_close_timeout=timedelta(minutes=10),
                        retry_policy=RetryPolicy(maximum_attempts=1),
                    )
                except Exception:  # noqa: BLE001 — history is never worth a red sweep
                    workflow.logger.warning(
                        "edge versioning failed for branch %s", plan.branch,
                    )
        finally:
            # Best-effort, and never allowed to mask the real outcome: an export
            # left behind is a full copy of a branch tree on the shared volume.
            try:
                await workflow.execute_activity(
                    cleanup_branch_export,
                    args=[export_path],
                    start_to_close_timeout=timedelta(seconds=60),
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
            except Exception:  # noqa: BLE001, S110 — see comment above
                workflow.logger.warning(
                    "could not clean up the export at %s", export_path,
                )
        # Reached only when the analysis completed. A raise propagates to the caller, which
        # records it in `errors`; a failure to clean up an export does not unmake a rebuild,
        # which is why this sits after the `finally` and not inside the `try`.
        return True
