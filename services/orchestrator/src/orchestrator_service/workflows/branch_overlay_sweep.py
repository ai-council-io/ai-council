"""The sweep that keeps branch overlays fresh without anybody pressing a button (audit AF-63).

`SyncBranchesWorkflow` was the only thing that recomputes a branch overlay, and the only thing
that starts it is a human on the branches screen. So the answer a branch reader got was as fresh
as the last time somebody happened to look — and after AF-66 there is a second way to go stale
that nobody could have noticed by looking: the BASE moving underneath a branch that never moved
at all.

## Why a sweep, and not a step inside the analysis

The analysis pipeline already sweeps branches (step 2.6b) and now also asks for a refresh (step
2.6d), but it cannot be the only trigger: a branch that gets pushed while nothing is analysed
would keep a stale overlay indefinitely, and the base moves for reasons other than an analysis
run. A schedule asks a durable question — "which overlays no longer describe their branch?" —
and the answer is computed from state that already exists, so no route has to remember anything.

The shape: one schedule entry rather than N, a child per project with a deterministic id, one
poisoned project never blocking the others.

## Why this is affordable

The bound is not here — it is in graph-service, where the data is (`branches.stale_overlays`):
only branches whose last commit is inside the activity window or that somebody actually asked
about, and at most a handful per REPOSITORY per fire (the branch sweep runs once per repository,
so that is the unit the bound is applied in). That matters, and it is measured rather than
assumed: this install carries 1 947 branches with 19 overlays, so an unbounded sweep would order
about 1 900 full branch analyses on its first fire, most of them for a mirrored repository whose
branches nobody has opened in years.

What the bound held back is reported by the pass it bounded (`overlays_deferred`,
`overlays_dormant`), because a work list of five with eighty-five unmentioned reads as "five
branches lag". Those numbers used to be SUMMED HERE, and that is exactly why this fire waited
for every child it started — measured on the live stand, 19 projects with one carrying 777
branches took about an hour against an hourly interval, and the schedule's `SKIP` policy then
dropped the next fire outright (audit AF-204). Each pass now journals its own row
(`branch_sync_run`), the fire is seconds, and no fire is skipped.

## Cost when there is nothing to do

One state-service query for the project roster, then one child STARTED per project. A project
whose overlays are all current starts no analysis at all — the recompute chain runs only for
what `stale_overlays` returns.

## Why there is no concurrency knob any more

There was one (`_MAX_CONCURRENT_PROJECTS = 3`), and it bounded how many children ran at once
*because this workflow held a slot open for the whole of each child*. Starting and abandoning
removes the slot, and the bound that remains is the one that was always doing the real work:
the child's id is deterministic per project, so a pass already running absorbs the next
request instead of racing it. A fire cannot pile work on a project that is still busy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    # Imported HERE, in the module that decodes it, and not only for the annotation below.
    # The child hands back a `BranchSyncResult` whose `stale_overlays` field is a list of
    # another dataclass, and Temporal resolves that field's postponed annotation with
    # `get_type_hints` INSIDE the workflow sandbox. Without this import the defining module is
    # not in the sandbox's `sys.modules`, the forward reference `StaleOverlaySpec` fails to
    # evaluate, and the workflow TASK fails — which no `try/except` here can catch and which
    # Temporal retries about once a minute forever. Measured, not feared: the sweep hung
    # exactly that way until this line existed (the same trap `activities/version_edges.py`
    # documents for activity results).
    from orchestrator_service.activities.branch_sync_runs import TRIGGER_SWEEP
    from orchestrator_service.activities.project_poll import (
        ProjectToAnalyze,
        list_all_projects_for_analysis,
    )

    # Imported HERE, in the module that decodes it, and NOT for an annotation — there is no
    # longer one to write, because the fire starts the child and never awaits it. Temporal
    # still decodes the child's result when it resolves, and it resolves that dataclass's
    # nested `stale_overlays` annotation with `get_type_hints` INSIDE the workflow sandbox,
    # where only the modules this file NAMES exist. `ruff --fix` deleted this line as unused
    # on 2026-08-20 and the sandbox gate went red within the minute — which is the whole
    # reason that gate exists (audit AF-202), because the alternative is a workflow TASK that
    # cannot activate, catchable by nothing and retried forever.
    from orchestrator_service.activities.sync_branches import (  # noqa: F401
        BranchSyncResult,
    )
    from orchestrator_service.failure_messages import human_reason
    from orchestrator_service.workflow_ids import branch_sync_workflow_id
    from orchestrator_service.workflows.sync_branches import (
        SyncBranchesInput,
        SyncBranchesWorkflow,
    )

_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)

#: One project's whole branch sweep: refs fetched, branches reconciled, the stale overlays this
#: fire is allowed to take recomputed. Generous because a first overlay pass is a full analysis;
#: the number of them is what the per-sweep budget bounds, not their duration.
_PROJECT_TIMEOUT = timedelta(hours=2)


@dataclass
class BranchOverlaySweepInput:
    """Input — reserved (e.g. a per-run project allowlist)."""


@dataclass
class BranchOverlaySweepResult:
    """What the FIRE did — not what the passes it started did.

    The overlay counters used to live here, summed out of every child's return value, which
    is why the fire had to wait for them (audit AF-204). They now live in ``branch_sync_run``,
    written by each pass, where they also survive the fire and reach the branches screen.
    A sweep that reported them here would have to wait again to compute them.
    """

    #: Passes this fire started.
    projects_started: int = 0
    #: Projects whose pass was already running — the button, or the previous fire still going.
    #: Neither work this fire started nor a failure, so it is neither counter's business.
    already_running: int = 0
    #: One line per project that could not be started, with its reason. A bare count tells an
    #: operator nothing they can act on.
    errors: list[str] = field(default_factory=list)
    #: Projects left alone because their row switches scheduled analysis off
    #: (``settings.scheduled_analysis.enabled``): a pass rewrites a project's branch nodes and its
    #: journal, and a frozen reference must keep them as they are.
    paused: list[str] = field(default_factory=list)


def _to_sweep(projects: list[ProjectToAnalyze], result: BranchOverlaySweepResult) -> list[str]:
    """The roster's ids in its order, without the paused projects, which ``result`` names instead.

    `dict.fromkeys` keeps the roster's order, so the same projects are served first when a fire
    cannot get through all of them — the alternative is a set, whose iteration order would starve a
    different arbitrary tail every time.
    """
    result.paused = [p.project_id for p in projects if p.project_id and not p.scheduled_analysis]
    return list(dict.fromkeys(p.project_id for p in projects if p.project_id and p.scheduled_analysis))


def _say(result: BranchOverlaySweepResult) -> None:
    workflow.logger.info(
        "Branch overlay sweep: %d projects started, %d already running, %d could not start, %d paused%s. "
        "What each pass did is journalled by the pass itself (branch_sync_run).",
        result.projects_started, result.already_running, len(result.errors), len(result.paused),
        f" — {', '.join(result.paused)}" if result.paused else "",
    )


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class BranchOverlaySweepWorkflow:
    """Refresh every project's stale branch overlays, within the bounds graph-service applies.

    Fails FAST on nondeterminism rather than taking Temporal's default infinite workflow-task
    retry: each fire carries its own timestamped workflow id, every action is idempotent (the
    child's id is deterministic, the recompute stamps a watermark), and the schedule brings the
    next one round. The default would retry a poisoned task about once a minute forever, which
    is the 2026-07-08 incident.
    """

    @workflow.run
    async def run(self, inp: BranchOverlaySweepInput) -> BranchOverlaySweepResult:
        del inp
        result = BranchOverlaySweepResult()
        projects = await workflow.execute_activity(
            list_all_projects_for_analysis,
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_STATE_RETRY,
        )
        project_ids = _to_sweep(projects, result)

        for project_id in project_ids:
            try:
                await workflow.start_child_workflow(
                    SyncBranchesWorkflow.run,
                    SyncBranchesInput(project_id=project_id, trigger=TRIGGER_SWEEP),
                    id=branch_sync_workflow_id(project_id),
                    task_queue=workflow.info().task_queue,
                    execution_timeout=_PROJECT_TIMEOUT,
                    # Started and ABANDONED, not awaited (audit AF-204). See the module
                    # docstring: waiting is what let one project occupy the whole interval.
                    parent_close_policy=ParentClosePolicy.ABANDON,
                    # Duplicates are fine across TIME — a later fire legitimately refreshes
                    # again. The deterministic id is what keeps two from overlapping.
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                )
            except WorkflowAlreadyStartedError:
                # Either somebody pressed the button, or the previous fire's pass for this
                # project is still going. Both are the product working, and both are what
                # keeps the fan-out from piling up without any counter of its own: the
                # deterministic id IS the concurrency bound now.
                result.already_running += 1
                continue
            except Exception as exc:  # noqa: BLE001 — one project must not cost the sweep
                workflow.logger.warning(
                    "Branch overlay sweep could not start project %s: %s", project_id, exc,
                )
                result.errors.append(f"{project_id}: {human_reason(exc)}")
                continue
            result.projects_started += 1

        _say(result)
        return result
