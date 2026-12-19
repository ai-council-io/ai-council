"""Enqueue an analysis into a project's ``AnalysisQueueWorkflow``.

Two activities, one seam. Sweeps live inside workflows and cannot call
``signal_with_start`` directly, so they go through an activity that reaches
Temporal via ``health.get_temporal_client()`` — the same seam
``activities/task_lifecycle_reconciliation.py`` uses (and the same reason: reuse
the worker's process-wide client rather than dialling per invocation).

* :func:`enqueue_analysis` — fire and forget. Used by the push-to-main poll,
  which must stay a fast five-minute sweep.
* :func:`enqueue_and_await_analysis` — enqueue, then block until the job row
  reaches a terminal state. Used by the nightly sweep, which holds its
  ``Semaphore(_MAX_CONCURRENT_ANALYSES)`` slot for the whole analysis: the
  per-project queue cannot bound concurrency ACROSS projects, so the sweep's
  global cap has to be preserved by the caller staying blocked.

Idempotency under activity retry
--------------------------------
Both take a spec whose ``job_id`` was created by a SEPARATE activity, so it is
already recorded in the calling workflow's history and a retry receives the same
id. ``enqueue_and_await_analysis`` additionally short-circuits when the job is
already terminal, and the queue itself drops a duplicate ``request_key``. A
retried activity therefore observes the existing analysis instead of starting a
second one.

Failure model
-------------
``enqueue_and_await_analysis`` never RAISES on a failed analysis — it returns
``"failed"``. Raising would make Temporal retry the activity, which would
enqueue and run the analysis all over again. A missing Temporal client, by
contrast, means the enqueue did not happen at all: that raises, so the retry can
fix it and the caller is never told the work was scheduled when it was not.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import timedelta

from ai_council_proto.ai_council.state.v1 import (
    GetJobRequest,
    JobStatus,
    StateServiceStub,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.service import RPCError

from orchestrator_service.analysis_request import (
    ENQUEUE_SIGNAL,
    MAIN_POLL_RETRY_SHA_QUERY,
    QUEUE_WORKFLOW_TYPE,
    AnalysisQueueInput,
    AnalysisRequestSpec,
    queue_workflow_id,
)
from orchestrator_service.config import settings
from orchestrator_service.health import get_temporal_client
from orchestrator_service.temporal_errors import is_workflow_not_found

logger = logging.getLogger(__name__)

_POLL_INTERVAL_SECONDS = 10.0
MAIN_POLL_RETRY_QUERY_TIMEOUT = timedelta(seconds=30)

_TERMINAL_STATUSES: dict[JobStatus, str] = {
    JobStatus.COMPLETED: "completed",
    JobStatus.FAILED: "failed",
    JobStatus.CANCELLED: "cancelled",
}


def _resolve_temporal_client() -> Client | None:
    """Seam: the worker's process-wide client (patched in tests)."""
    return get_temporal_client()


def _heartbeat(job_id: str) -> None:
    """Heartbeat when running inside an activity context; no-op otherwise.

    Mirrors ``prepare_project_root._spawn_heartbeat``: a heartbeat is a
    liveness hint, never a reason to fail the work it is reporting on.
    """
    with contextlib.suppress(Exception):
        activity.heartbeat(job_id)


async def _signal_with_start(spec: AnalysisRequestSpec) -> None:
    client = _resolve_temporal_client()
    if client is None:
        raise RuntimeError(
            "Temporal client unavailable — cannot enqueue analysis for "
            f"project {spec.project_id}",
        )
    await client.start_workflow(
        QUEUE_WORKFLOW_TYPE,
        AnalysisQueueInput(project_id=spec.project_id),
        id=queue_workflow_id(spec.project_id),
        task_queue=settings.task_queue,
        start_signal=ENQUEUE_SIGNAL,
        start_signal_args=[spec],
        # Attach to the project's live queue; only start one when none exists.
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
    )
    logger.info(
        "Enqueued analysis: project=%s job=%s key=%s mode=%s",
        spec.project_id, spec.job_id, spec.request_key, spec.mode,
    )


async def _job_outcome(job_id: str) -> str | None:
    """Terminal outcome of ``job_id``, or ``None`` while it is still in flight."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        response = await stub.get_job(GetJobRequest(id=job_id))
    finally:
        await close_channel_safely(channel)
    return _TERMINAL_STATUSES.get(response.job.status)


@activity.defn
async def enqueue_analysis(spec: AnalysisRequestSpec) -> None:
    """Signal-with-start the project's queue; do not wait for the analysis."""
    await _signal_with_start(spec)


@activity.defn
async def read_main_poll_retry_sha(project_id: str) -> str:
    """Read the latest failed poll's observed SHA from its queue, if any."""
    client = _resolve_temporal_client()
    if client is None:
        raise RuntimeError(f"Temporal client unavailable for project {project_id}")
    handle = client.get_workflow_handle(queue_workflow_id(project_id))
    deadline = deadline_for_budget(MAIN_POLL_RETRY_QUERY_TIMEOUT.total_seconds())
    try:
        return await handle.query(
            MAIN_POLL_RETRY_SHA_QUERY,
            result_type=str,
            rpc_timeout=timedelta(seconds=deadline) if deadline is not None else None,
        )
    except RPCError as exc:
        if is_workflow_not_found(exc):
            return ""
        raise


@activity.defn
async def enqueue_and_await_analysis(spec: AnalysisRequestSpec) -> str:
    """Enqueue and block until the job is terminal.

    Returns ``"completed"`` / ``"failed"`` / ``"cancelled"``. Heartbeats while
    polling so Temporal can tell a long analysis from a dead worker.
    """
    # Retry idempotency: a previous attempt may have already run this analysis
    # to completion. Re-enqueuing would analyse the project a second time.
    already = await _job_outcome(spec.job_id)
    if already is not None:
        logger.info(
            "Analysis job %s already %s — not re-enqueuing", spec.job_id, already,
        )
        return already

    await _signal_with_start(spec)

    while True:
        _heartbeat(spec.job_id)
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        outcome = await _job_outcome(spec.job_id)
        if outcome is not None:
            logger.info(
                "Analysis job %s finished as %s (project=%s)",
                spec.job_id, outcome, spec.project_id,
            )
            return outcome
