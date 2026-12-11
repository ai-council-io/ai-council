"""Periodic sweep workflow that reconciles dev_server rows with agents (T10.4.c.2.b).

Closes the C-4 reconciliation loop established in T10.4.a (the agent's
in-memory DevServerRegistry does not survive an agent restart, so
durable ``dev_server.status=running`` rows can become stale).  This
workflow runs on a Temporal schedule (default every 60 seconds) and
for each row with ``status=running``:

  1. Calls ``reconcile_dev_server`` (T10.4.c.2.a) which itself dispatches
     ``agent.GetDevServerStatus`` and:
     - RUNNING → no-op (truth aligned, Caddy route presumed registered).
     - STOPPED → tear down Caddy + flip state to ``stopped``.
     - CRASHED → tear down Caddy + flip state to ``crashed``.
     - NOT_FOUND → tear down Caddy + flip state to ``crashed`` with
       "agent restart" error_message.

Per-row failures are logged and swallowed at the workflow level so a
single broken row does not poison the entire sweep.  Temporal's retry
policy on the individual reconcile activity still gives transient
state-service / agent-gateway failures a fair shot before they bubble
up to this layer.

Trigger choice (vs. NATS event on agent-reconnect, vs. signal-driven):
periodic sweep matches the existing ``CloseStaleSessions`` /
``ProjectMainPoll`` / ``TaskMrPoll`` patterns in this codebase.  Agent
reconnects are rare (each = one agent restart); dev-server crashes
during an active session are rarer still.  60-second sweep latency
is acceptable for the UI to flip from stale "running" to truthful
"crashed".  If user-visible latency becomes a problem, a follow-up can
add a NATS-event optimisation that fires a one-shot per-VM reconcile
ahead of the next scheduled tick.

Self-healing: if the workflow itself crashes mid-sweep, the next
scheduled tick (60 s later) re-attempts the full set.  No durable
state is kept by the workflow.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.dev_server import (
        list_running_dev_servers,
        reconcile_dev_server,
    )


@dataclass
class DevServerReconciliationSweepInput:
    """Input passed to every scheduled firing.

    Static — the schedule re-uses the same input each tick.  No
    parameters needed today; reserved for future filters (e.g.
    per-VM reconcile in response to a targeted reconnect event).
    """


@dataclass
class DevServerReconciliationSweepOutput:
    """Sweep telemetry surfaced back to operators via Temporal UI.

    ``examined_count`` is how many ``status=running`` rows we saw;
    ``reconciled_count`` is how many of those resulted in a state
    flip (i.e. the agent disagreed with the durable row);
    ``failed_count`` is the per-row error count that we swallowed
    so a single broken row didn't poison the sweep.

    ``failed_task_ids`` is the explicit list (capped at 20 to keep
    Temporal history compact) so an operator inspecting a failing
    sweep can see which tasks need manual investigation.
    """

    examined_count: int = 0
    reconciled_count: int = 0
    failed_count: int = 0
    failed_task_ids: list[str] = field(default_factory=list)


# Per-row reconcile activity timeout: covers one agent dispatch
# (typically <1s) + one state-service write (typically <100ms) +
# one Caddy admin PATCH (typically <100ms).  10s is generous — a
# stuck row should fail and let the sweep move on.
_RECONCILE_TIMEOUT = timedelta(seconds=10)

# List activity is a single state-service round-trip; tight timeout.
_LIST_TIMEOUT = timedelta(seconds=10)

# Maximum failed-task-id strings we surface in the result.  Each
# task_id is at most ~50 chars so 20 keeps the output well under
# a kilobyte even in pathological cases.
_MAX_FAILED_TASK_IDS_IN_OUTPUT = 20

# Per-row reconcile is allowed at most 2 retries — the underlying
# activity classifies caller-mistake errors as non-retryable
# ApplicationErrors anyway (Temporal stops fast on those); this
# policy only governs transient transport / 5xx scenarios.
_RECONCILE_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=5),
)

# List activity retries more aggressively — it's a single read; if
# state-service is briefly unavailable, we'd rather retry than miss
# a whole sweep tick.
_LIST_RETRY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=10),
)


# FAIL FAST on a replay mismatch (ADR-047 rule 4) instead of taking Temporal's
# default of retrying the workflow task forever. This workflow runs from a
# SCHEDULE, under a fixed workflow id, so a run stuck re-attempting a
# nondeterministic task blocks every subsequent firing silently — the sweep
# stops and nothing reports it, because from Temporal's side the workflow is
# merely still working. It holds no durable state, so failing costs nothing:
# the next tick re-attempts the whole pass.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class DevServerReconciliationSweepWorkflow:
    """Periodic per-row C-4 reconciliation of dev_server rows."""

    @workflow.run
    async def run(
        self, input: DevServerReconciliationSweepInput,
    ) -> DevServerReconciliationSweepOutput:
        # input currently unused; reserved for future filters.
        _ = input

        rows = await workflow.execute_activity(
            list_running_dev_servers,
            start_to_close_timeout=_LIST_TIMEOUT,
            retry_policy=_LIST_RETRY,
        )

        examined = len(rows)
        reconciled = 0
        failed_task_ids: list[str] = []

        for row in rows:
            try:
                result = await workflow.execute_activity(
                    reconcile_dev_server,
                    args=[row.task_id, row.vm_id],
                    start_to_close_timeout=_RECONCILE_TIMEOUT,
                    retry_policy=_RECONCILE_RETRY,
                )
                if result.state_changed:
                    reconciled += 1
            except Exception as exc:  # noqa: BLE001 — per-row swallow
                # Log + continue so one broken row can't poison the
                # whole sweep.  The activity's own retry policy
                # already gave transient failures a chance; if it
                # bubbled here, manual investigation needed.
                workflow.logger.warning(
                    "Reconcile failed for task=%s vm=%s: %s",
                    row.task_id, row.vm_id, exc,
                )
                if len(failed_task_ids) < _MAX_FAILED_TASK_IDS_IN_OUTPUT:
                    failed_task_ids.append(row.task_id)

        workflow.logger.info(
            "Dev-server reconciliation sweep: examined=%d reconciled=%d failed=%d",
            examined, reconciled, len(failed_task_ids),
        )
        return DevServerReconciliationSweepOutput(
            examined_count=examined,
            reconciled_count=reconciled,
            failed_count=len(failed_task_ids),
            failed_task_ids=failed_task_ids,
        )
