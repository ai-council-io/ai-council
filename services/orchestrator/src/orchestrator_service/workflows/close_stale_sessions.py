"""Temporal workflow that sweeps orphaned agent sessions.

Runs every 15 minutes via the ``close-stale-sessions`` Temporal
schedule (auto-registered on orchestrator startup). The workflow is
trivial — orchestration only — all SQL lives behind the
``CloseStaleSessions`` RPC of telemetry-service.

Why this exists: the in-memory mcp-server boundary detector closes
sessions only when its 30 min heartbeat scan fires AND the process is
still alive. mcp-server crashes / restarts leave dangling
``agent_session`` rows with ``ended_at IS NULL`` forever, polluting
the live dashboard. The SessionEnd hook now closes proactively, but
this sweeper is the safety net for cases the hook misses (mcp-server
crash before the hook even fires, clients without the telemetry hook
or without a session end — Codex, Antigravity, opencode — etc.).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.close_stale_sessions import (
        close_stale_sessions_activity,
    )


@dataclass
class CloseStaleSessionsInput:
    """Input passed to every scheduled firing.

    Static — the schedule re-uses the same input each tick.
    ``inactivity_minutes`` is generous (60) so it never races with the
    primary mcp-server timeout (30 min); we only catch what mcp-server
    couldn't.
    """

    inactivity_minutes: int = 60


@dataclass
class CloseStaleSessionsOutput:
    closed_count: int = 0


# FAIL FAST on a replay mismatch (ADR-047 rule 4) instead of taking Temporal's
# default of retrying the workflow task forever. This workflow runs from a
# SCHEDULE, under a fixed workflow id, so a run stuck re-attempting a
# nondeterministic task blocks every subsequent firing silently — the sweep
# stops and nothing reports it, because from Temporal's side the workflow is
# merely still working. It holds no durable state, so failing costs nothing:
# the next tick re-attempts the whole pass.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class CloseStaleSessionsWorkflow:
    """Sweep orphaned agent sessions; orchestration-only."""

    @workflow.run
    async def run(
        self, input: CloseStaleSessionsInput,
    ) -> CloseStaleSessionsOutput:
        closed = await workflow.execute_activity(
            close_stale_sessions_activity,
            args=[input.inactivity_minutes],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=2),
                maximum_interval=timedelta(seconds=10),
            ),
        )
        return CloseStaleSessionsOutput(closed_count=closed)
