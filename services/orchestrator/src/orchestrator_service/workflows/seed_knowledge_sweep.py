"""The sweep that makes the history seed actually run (audit AF-3).

`SeedProjectKnowledgeWorkflow` existed for two days with no caller anywhere: registered in the
worker, startable only by hand in Temporal, knowing four arguments. This is what starts it.

## Why a sweep rather than a hook on the route that links a repository

A project acquires its first forge repository by THREE different routes today — created with
repositories, linked to a forge, or given one afterwards — and will acquire more. Starting the
seed from each of them is precisely the hand-maintained registry this codebase has been bitten
by four times (`APP_SERVICES` three times, the Neo4j label index once), and the failure is
always the same shape: the route added next month does not know, nothing breaks loudly, and
the gap surfaces months later as "why is this project's base empty?".

A sweep asks a durable question instead — "which repositories have no successful seed?" — and
the answer is a JOIN over state that already exists. The question says REPOSITORIES, not forge
repositories: since the seed can read a history as commits, a row with no forge identity is
walkable too, and the selection stopped filtering on `provider` altogether. Nobody has to remember it, and it
covers every project that ALREADY exists, which a creation-path hook never would.

The shape is `ProjectMainPollSweepWorkflow`'s, for its reasons: one schedule entry rather than
N, per-project state already in Postgres, small Temporal history per fire, and one poisoned
project never blocking the others.

## Why this does not contradict AM-11.3's own design note

AM-11.3 refused to carry "have I done this yet" state — inside `AnalyzeProjectWorkflow`, where
it would have been bookkeeping bolted onto a workflow with no reason to know about it. Here
that state IS the subject: a sweep whose entire job is "seed what has not been seeded" has
exactly one thing to know, and it reads it from a journal the operator reads too.

## Cost when there is nothing to do

Zero forge calls. A repository with a successful run drops out of the eligibility JOIN, so a
settled deployment costs one state-service query per hour and starts no children at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.seed_runs import list_repositories_to_seed
    from orchestrator_service.failure_messages import human_reason
    from orchestrator_service.workflow_ids import seed_workflow_id
    from orchestrator_service.workflows.seed_project_knowledge import (
        SeedProjectKnowledgeInput,
        SeedProjectKnowledgeWorkflow,
    )

_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)

@dataclass
class SeedKnowledgeSweepInput:
    """Input — reserved for future fields (e.g. a per-run project allowlist)."""


@dataclass
class SeedKnowledgeSweepResult:
    projects_started: int = 0
    #: Projects whose seed was already running — usually because someone pressed the button.
    #: Separate from both counters beside it: it is neither work this fire started nor a
    #: failure, and folding it into either would misreport a product that is working.
    already_running: int = 0
    repositories_pending: int = 0
    #: Projects whose child failed to start or blew up. One per project, with its reason —
    #: a bare count tells an operator nothing they can act on.
    errors: list[str] = field(default_factory=list)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class SeedKnowledgeSweepWorkflow:
    """Start a seed for every project that still owes one.

    Fails fast on nondeterminism like the other fixed-id sweeps: a zombie sweep on a fixed
    workflow id silently blocks every future scheduled fire, which is worse than a visible
    failure the next fire retries.
    """

    @workflow.run
    async def run(self, inp: SeedKnowledgeSweepInput) -> SeedKnowledgeSweepResult:
        del inp
        result = SeedKnowledgeSweepResult()
        targets = await workflow.execute_activity(
            list_repositories_to_seed,
            args=["", False],
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_STATE_RETRY,
        )
        if not targets.resolved:
            # Errors as data, and the sweep does NOT pretend the roster is empty: an
            # unreadable list means "unknown", and the next fire asks again.
            result.errors.append(f"could not read the repository list: {targets.error}")
            return result

        result.repositories_pending = len(targets.targets)
        # One child per PROJECT, not per repository: the child walks the whole project, and
        # its deterministic id is what makes a second request attach rather than duplicate.
        # `dict.fromkeys` keeps the roster's order, so the oldest project is served first
        # when a fire cannot get through all of them.
        project_ids = list(dict.fromkeys(t.project_id for t in targets.targets))

        for project_id in project_ids:
            try:
                await workflow.execute_child_workflow(
                    SeedProjectKnowledgeWorkflow.run,
                    SeedProjectKnowledgeInput(
                        project_id=project_id, triggered_by="sweep",
                    ),
                    id=seed_workflow_id(project_id),
                    task_queue=workflow.info().task_queue,
                    # No execution timeout on the child. Its real bound is per repository —
                    # thirty minutes on the seed activity — and a second, blunter cap on top
                    # would silently win on a project with several repositories, killing work
                    # that was proceeding. That is the failure mode incident b2d6b03a is
                    # about: every layer is a cap, and the shortest one fires with an error
                    # that names itself rather than the cause.
                    #
                    # Duplicates are allowed across TIME (a later sweep may legitimately
                    # re-seed a repository whose first attempt failed); the deterministic id
                    # is what keeps two from overlapping.
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                )
                result.projects_started += 1
            except WorkflowAlreadyStartedError:
                # Someone pressed the button and that run is still going. Not an error —
                # counting it as one would fill an operator's screen with failures whose
                # cause is the product working.
                result.already_running += 1
            except Exception as exc:  # noqa: BLE001 — one project must not cost the sweep
                workflow.logger.warning(
                    "Knowledge seed sweep failed for project %s: %s", project_id, exc,
                )
                result.errors.append(f"{project_id}: {human_reason(exc)}")

        workflow.logger.info("Knowledge seed sweep: %s", result)
        return result
