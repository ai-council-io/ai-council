"""Orphan ``AnalysisQueueWorkflow`` reconciliation sweep activity (ADR-164).

What it does NOT do, first. It does not end a queue at the moment its project is deleted: an orphan
lives until the first sweep after the age floor (up to about two hours with the defaults). It never
ends a queue whose project state-service did not answer about, a queue that still holds a job, or a
queue that would not say whether it does — a queue stuck on a replay error cannot answer and is
therefore never cleaned here. And it knows about ONE kind of workflow: the per-project analysis
queue, the only immortal workflow keyed by a project. ``TaskLifecycleWorkflow`` has its own sweep
(T14.3, ADR-145); a workflow started by hand on a queue no worker polls is outside both.

Every project gets one ``analysis-queue-<project_id>`` workflow (ADR-052). It never returns — it
only continues as new — and deleting the project removes its rows from every store without ever
reaching Temporal, so the queue waits for a signal that will never come. Measured on the local
stand, 2026-09-24: 166 of 194 running queues belonged to projects that no longer existed, the oldest
started 2026-07-10, most of them left behind by the smoke gate's projects.

A queue is terminated only when three independent answers agree:

  * the project row is ABSENT — ``state.GetProject`` said ``NOT_FOUND``. A row in any state keeps the
    queue, and so does any other outcome of the lookup: uncertainty never terminates;
  * the queue is older than the age floor — the create-race guard T14.3 uses;
  * the queue itself says it holds no job (``active_job_ids`` is empty). A gone project's queued
    jobs are failed by the queue's own late resolve (``project_gone``), so a busy queue is left to
    finish and the next sweep finds it idle. A queue that does not answer is left alone.

The project is asked before the queue, so a live project's queue is never queried at all.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

import grpclib
import grpclib.const
from ai_council_proto.ai_council.state.v1 import GetProjectRequest, StateServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity
from temporalio.client import Client

from orchestrator_service.analysis_request import (
    ACTIVE_JOB_IDS_QUERY,
    QUEUE_WORKFLOW_TYPE,
    queue_workflow_id,
)
from orchestrator_service.config import settings
from orchestrator_service.health import get_temporal_client

logger = logging.getLogger(__name__)

_QUEUE_ID_PREFIX = queue_workflow_id("")
# Server-side visibility filter: only Running queues ever reach the per-workflow gates.
_LIST_QUERY = f"WorkflowType = '{QUEUE_WORKFLOW_TYPE}' AND ExecutionStatus = 'Running'"

#: Ids surfaced in the result, which lands in Temporal history. The counts stay exact.
MAX_TERMINATED_IDS_IN_OUTPUT = 50

TERMINATE_REASON = "orphaned: the project row was deleted from state-service (ADR-164)"


@dataclass
class AnalysisQueueReconcileResult:
    """Sweep telemetry, surfaced in the Temporal UI and the orchestrator log."""

    examined: int = 0
    terminated: int = 0
    skipped_live: int = 0
    skipped_young: int = 0
    skipped_busy: int = 0
    #: state-service or the queue did not answer — left alone, asked again next sweep.
    uncertain: int = 0
    #: The terminate call itself failed.
    failed: int = 0
    terminated_project_ids: list[str] = field(default_factory=list)


class _ProjectRowsProtocol(Protocol):
    async def exists(self, project_id: str) -> bool | None: ...

    async def close(self) -> None: ...


class _ProjectRows:
    """Whether a project row exists, asked over ONE state-service channel for the whole sweep."""

    def __init__(self) -> None:
        self._stub, self._channel = create_stub(StateServiceStub, settings.state_service_host)

    async def exists(self, project_id: str) -> bool | None:
        """``True`` present, ``False`` on ``NOT_FOUND``, ``None`` when the lookup itself failed."""
        try:
            await self._stub.get_project(GetProjectRequest(id=project_id))
            return True
        except grpclib.GRPCError as exc:
            if exc.status == grpclib.const.Status.NOT_FOUND:
                return False
            logger.warning("get_project lookup failed for project %s: %s", project_id, exc)
            return None
        except Exception as exc:  # noqa: BLE001 — transport/unknown → uncertain
            logger.warning("get_project transport error for project %s: %s", project_id, exc)
            return None

    async def close(self) -> None:
        await close_channel_safely(self._channel)


def _resolve_temporal_client() -> Client | None:
    """Seam: the worker's process-wide client (patched in tests)."""
    return get_temporal_client()


def _open_project_rows() -> _ProjectRowsProtocol:
    """Seam: the state-service lookup (patched in tests)."""
    return _ProjectRows()


async def _holds_no_job(client: Client, wf_id: str) -> bool | None:
    """Whether the queue says it owns no job; ``None`` when it did not answer."""
    try:
        active = await client.get_workflow_handle(wf_id).query(ACTIVE_JOB_IDS_QUERY, result_type=list[str])
    except Exception as exc:  # noqa: BLE001 — an unanswered query is not an answer
        logger.warning("Analysis queue %s did not answer active_job_ids: %s — left alone", wf_id, exc)
        return None
    return not active


@activity.defn
async def sweep_orphan_analysis_queues() -> AnalysisQueueReconcileResult:
    """List Running analysis queues and terminate those whose project is gone."""
    client = _resolve_temporal_client()
    if client is None:
        # The worker sets the client before it serves; its absence is a misconfigured run, and a
        # swallowed no-op would hide a broken sweep for good.
        raise RuntimeError("Temporal client unavailable — cannot run the analysis-queue sweep")

    min_age = settings.analysis_queue_orphan_min_age_seconds
    now = datetime.now(UTC)
    result = AnalysisQueueReconcileResult()
    rows = _open_project_rows()
    try:
        async for wf in client.list_workflows(_LIST_QUERY):
            result.examined += 1
            if not wf.id.startswith(_QUEUE_ID_PREFIX):
                continue
            project_id = wf.id[len(_QUEUE_ID_PREFIX):]

            if wf.start_time is None or (now - wf.start_time).total_seconds() < min_age:
                result.skipped_young += 1
                continue

            exists = await rows.exists(project_id)
            if exists is None:
                result.uncertain += 1
                continue
            if exists:
                result.skipped_live += 1
                continue

            idle = await _holds_no_job(client, wf.id)
            if idle is None:
                result.uncertain += 1
                continue
            if not idle:
                result.skipped_busy += 1
                continue

            try:
                await client.get_workflow_handle(wf.id, run_id=wf.run_id).terminate(reason=TERMINATE_REASON)
            except Exception as exc:  # noqa: BLE001 — per-queue isolation
                logger.warning("Failed to terminate orphan analysis queue %s: %s", wf.id, exc)
                result.failed += 1
                continue
            result.terminated += 1
            if len(result.terminated_project_ids) < MAX_TERMINATED_IDS_IN_OUTPUT:
                result.terminated_project_ids.append(project_id)
            logger.info("Terminated orphan analysis queue %s (project row deleted)", wf.id)
    finally:
        await rows.close()

    logger.info(
        "Analysis-queue reconciliation sweep: examined=%d terminated=%d live=%d young=%d busy=%d "
        "uncertain=%d failed=%d",
        result.examined, result.terminated, result.skipped_live, result.skipped_young,
        result.skipped_busy, result.uncertain, result.failed,
    )
    return result
