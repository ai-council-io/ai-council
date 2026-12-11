"""Per-operation dev-server lifecycle workflows (T10.4.d).

Two thin workflows that wire the dev-server activities from T10.4.c.2.a
into Temporal-managed durable executions:

* ``StartDevServerWorkflow`` — allocate port → start_dev_server
  activity (which itself does Register state → agent Start → poll bind
  → register Caddy → flip state to running).
* ``StopDevServerWorkflow`` — stop_dev_server activity (which does
  unregister Caddy → agent Stop → unregister state row).

Both are **fire-and-forget** from the api-gateway's standpoint —
``orchestrator.StartDevServer`` / ``StopDevServer`` RPC calls
``client.start_workflow`` and returns the workflow id immediately;
the UI polls ``GET /tasks/{id}/dev-server`` (which reads state-service
directly) for status updates.

Deterministic workflow ids (``dev-server-start-<task_id>`` and
``dev-server-stop-<task_id>``) so a retried REST POST resolves to
the same execution instead of stacking up parallel attempts.  The
servicer surfaces ``WorkflowAlreadyStartedError`` as a clean
``ALREADY_EXISTS`` so the UI can render "in flight" without
re-triggering.

Why one workflow per operation (rather than a single long-running
``DevServerLifecycleWorkflow``): Start and Stop are short
(~5-15 seconds), event-driven by the user, and decoupled.  A
long-running workflow would need a signal handler for each operation
and the activities themselves are already idempotent — adding a
workflow layer for serialisation buys nothing here.  C-4 reconciliation
sweep (T10.4.c.2.b) is the orthogonal long-running watcher; Start /
Stop are user-initiated one-shots.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.dev_server import (
        StartDevServerResult,
        StopDevServerResult,
        allocate_dev_server_port,
        start_dev_server,
        stop_dev_server,
    )


@dataclass
class StartDevServerWorkflowInput:
    task_id: str
    vm_id: str
    command: str
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class StopDevServerWorkflowInput:
    task_id: str
    vm_id: str


# Allocate-port is a single state-service round-trip; tight timeout.
_ALLOCATE_TIMEOUT = timedelta(seconds=10)

# Start covers: state.Register + agent dispatch + 5s bind-verification
# poll + Caddy PATCH + state.Update.  30s gives generous headroom over
# the 5s bind window (T10.4.c.2.a hand-off note).
_START_TIMEOUT = timedelta(seconds=30)

# Stop covers: Caddy DELETE + agent dispatch + state.Unregister.
# 15s headroom over typical <1s for each step.
_STOP_TIMEOUT = timedelta(seconds=15)

# Activity-level retries are minimal — the dev_server activities
# classify caller mistakes as non-retryable ApplicationErrors, so this
# policy only governs transient transport / 5xx scenarios.  2 attempts
# on allocate (cheap to retry); 1 attempt on Start (don't double-spawn
# a subprocess if Caddy or state writes flake); 2 on Stop (idempotent
# tear-down survives re-tries).
_ALLOCATE_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=5),
)
_START_RETRY = RetryPolicy(maximum_attempts=1)
_STOP_RETRY = RetryPolicy(
    maximum_attempts=2,
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=5),
)


@workflow.defn
class StartDevServerWorkflow:
    """Allocate a port then call the start_dev_server activity."""

    @workflow.run
    async def run(
        self, input: StartDevServerWorkflowInput,
    ) -> StartDevServerResult:
        port = await workflow.execute_activity(
            allocate_dev_server_port,
            args=[input.vm_id],
            start_to_close_timeout=_ALLOCATE_TIMEOUT,
            retry_policy=_ALLOCATE_RETRY,
        )
        return await workflow.execute_activity(
            start_dev_server,
            args=[
                input.task_id, input.vm_id, input.command, port,
                input.env,
            ],
            start_to_close_timeout=_START_TIMEOUT,
            retry_policy=_START_RETRY,
        )


@workflow.defn
class StopDevServerWorkflow:
    """Symmetric tear-down: Caddy → agent → state."""

    @workflow.run
    async def run(
        self, input: StopDevServerWorkflowInput,
    ) -> StopDevServerResult:
        return await workflow.execute_activity(
            stop_dev_server,
            args=[input.task_id, input.vm_id],
            start_to_close_timeout=_STOP_TIMEOUT,
            retry_policy=_STOP_RETRY,
        )
