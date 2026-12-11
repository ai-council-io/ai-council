"""Reconcile ``analysis_jobs`` rows against what Temporal actually holds.

A row that says ANALYZING is a CLAIM, and the thing that made the claim can stop
existing without withdrawing it. Three ways, all observed on this install:

* the analysis workflow died — terminated, or hit its 6h execution timeout;
* the workflow is alive but its workflow task fails on every attempt, so it
  makes no progress and cannot report anything (2026-08-18: an activity whose
  declared return type was narrower than the payload it returned; the workflow
  task failed to decode the result and Temporal retried it forever, with the
  graph already written and the row frozen at 61%);
* the queue that owned the request is gone, so nobody will ever drain it.

Nothing in any of those paths writes the row, so it stays open forever. Thirty-three
such rows existed when this was written, the oldest from 2026-07-12, and the cost
is not cosmetic: ``enqueue_and_await_analysis`` blocks until the row reaches a
terminal state, so the nightly sweep holds its concurrency slot for as long as the
lie stands, and in the UI "stuck" and "running" are the same picture.

Direction matters. The lifecycle sweep (T14.3) enumerates Temporal and asks the
DB — it hunts workflows whose row is gone. This one runs the other way: it
enumerates ROWS and asks Temporal, because a row is exactly what a dead workflow
leaves behind. Neither direction can see the other's orphans.

Safety is the whole design. Every write needs positive evidence that the run is
not coming back, and every uncertainty (Temporal unreachable, a query that does
not answer, a row the queue still owns) leaves the row exactly as it is. The
sweep never terminates a workflow: a stalled run recovers by itself once the code
that broke it is fixed and the history replays, which is how all seven runs of
the 2026-08-18 incident finished — and its final stamp then overwrites the FAILED
row with the truth.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob,
    JobStatus,
    ListNonTerminalJobsRequest,
    StateServiceStub,
    UpdateJobStatusRequest,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.tenant_scope import scope_every_company
from grpclib.client import Channel
from temporalio import activity
from temporalio.client import (
    Client,
    WorkflowExecutionDescription,
    WorkflowExecutionStatus,
    WorkflowHandle,
)

from orchestrator_service.analysis_request import (
    ACTIVE_JOB_IDS_QUERY,
    analysis_child_workflow_id,
    queue_workflow_id,
)
from orchestrator_service.config import settings
from orchestrator_service.health import get_temporal_client
from orchestrator_service.metrics import (
    analysis_jobs_open_beyond_floor,
    analysis_jobs_reconcile_blind_total,
    analysis_jobs_reconcile_last_success_timestamp_seconds,
    analysis_jobs_reconciled_total,
)
from orchestrator_service.temporal_errors import is_workflow_not_found

logger = logging.getLogger(__name__)

#: Wall-clock allowance for one sweep, and the source of both caps: the
#: workflow's ``start_to_close_timeout`` and the transport deadline of every RPC
#: this activity opens. One constant, two uses — two literals are two caps and
#: they drift (incident b2d6b03a).
RECONCILE_JOBS_BUDGET_S = 300

#: Workflow states that mean "this run is over". CONTINUED_AS_NEW is absent on
#: purpose: it is a run that handed off, not a run that ended.
_CLOSED_STATUSES = frozenset({
    WorkflowExecutionStatus.COMPLETED,
    WorkflowExecutionStatus.FAILED,
    WorkflowExecutionStatus.CANCELED,
    WorkflowExecutionStatus.TERMINATED,
    WorkflowExecutionStatus.TIMED_OUT,
})

#: Human names for the states above, for the message the row carries.
_STATUS_NAMES = {
    WorkflowExecutionStatus.COMPLETED: "completed",
    WorkflowExecutionStatus.FAILED: "failed",
    WorkflowExecutionStatus.CANCELED: "cancelled",
    WorkflowExecutionStatus.TERMINATED: "terminated",
    WorkflowExecutionStatus.TIMED_OUT: "timed out",
}

#: How many history events to read looking for the failure text of a stalled
#: run. Read from the END: the interesting event is the last WorkflowTaskFailed.
_HISTORY_SCAN_LIMIT = 400

#: Ids surfaced in the result. Counts stay exact; only the list is capped, so a
#: pathological sweep cannot bloat the workflow history.
_MAX_IDS_IN_OUTPUT = 50


@dataclass
class AnalysisJobReconcileResult:
    """Sweep telemetry, surfaced to operators through the Temporal UI."""

    examined: int = 0
    #: Rows closed because their workflow ended without reporting.
    reaped: int = 0
    #: Rows closed because their workflow is alive but not progressing.
    stalled: int = 0
    skipped_running: int = 0
    #: Rows the project's queue still owns — waiting or mid-drain.
    skipped_queued: int = 0
    #: Queues that could not answer. Counted, never guessed about.
    queue_unreachable: int = 0
    #: Lookups that failed for any other reason.
    uncertain: int = 0
    #: Rows we decided to close but could not write.
    write_failed: int = 0
    affected_job_ids: list[str] = field(default_factory=list)


def _resolve_temporal_client() -> Client | None:
    """Seam: the worker's process-wide client (patched in tests)."""
    return get_temporal_client()


def _state_stub() -> tuple[StateServiceStub, Channel]:
    """A state-service stub whose deadline is derived from this sweep's budget."""
    return create_stub(
        StateServiceStub,
        settings.state_service_host,
        timeout=deadline_for_budget(RECONCILE_JOBS_BUDGET_S),
    )


async def _open_jobs(older_than_seconds: int, limit: int) -> list[AnalysisJob]:
    """Rows still claiming to be open, oldest first, across every tenant.

    ``scope_every_company()`` is said out loud because that is what this is: a
    system sweep with no tenant of its own (ADR-065).
    """
    stub, channel = _state_stub()
    try:
        resp = await stub.list_non_terminal_jobs(
            ListNonTerminalJobsRequest(
                scope=scope_every_company(),
                older_than_seconds=older_than_seconds,
                limit=limit,
            ),
        )
        return list(resp.jobs)
    finally:
        await close_channel_safely(channel)


async def _close_job(job_id: str, reason: str) -> bool:
    """Stamp one row FAILED with the reason it is being closed.

    The reason is the whole point of writing at all: a row that goes FAILED with
    an empty message tells the reader only that we gave up on it.
    """
    stub, channel = _state_stub()
    try:
        await stub.update_job_status(
            UpdateJobStatusRequest(
                id=job_id,
                status=JobStatus.FAILED,
                error_message=reason,
            ),
        )
        return True
    except Exception:
        logger.warning("Could not close orphaned job %s", job_id, exc_info=True)
        return False
    finally:
        await close_channel_safely(channel)


async def _stall_reason(handle: WorkflowHandle[Any, Any], attempt: int) -> str:
    """Why a live workflow is not progressing, in the words of its own failure.

    Temporal does not persist every failed attempt (retries are transient), but
    it does record the first ones, so the last ``WorkflowTaskFailed`` in the
    history carries the real message — "Failed decoding arguments" rather than
    our guess at it. Best-effort: a history we cannot read still leaves the
    attempt count, which is already evidence.
    """
    message = ""
    try:
        scanned = 0
        async for event in handle.fetch_history_events():
            scanned += 1
            if scanned > _HISTORY_SCAN_LIMIT:
                break
            failed = getattr(event, "workflow_task_failed_event_attributes", None)
            if failed is not None and getattr(failed, "failure", None) is not None:
                message = failed.failure.message or message
    except Exception:  # noqa: BLE001 — the attempt count alone is enough
        logger.warning(
            "Could not read the failure text of a stalled workflow", exc_info=True,
        )
    detail = f" — {message}" if message else ""
    return (
        f"analysis is not progressing: its workflow task has failed "
        f"{attempt} times in a row and Temporal keeps retrying it{detail}. "
        "The analysis will re-report if the underlying fault is fixed and the "
        "workflow replays."
    )


class _Ownership(Enum):
    """What the project's queue says about one job.

    Four outcomes, not two, and each of them means something different to the
    reader of the row afterwards: a job the queue still holds must not be
    touched; a job it does not hold is orphaned but its workflow merely aged out
    of Temporal; a project with NO queue never had anything to run it; and a
    queue that would not answer is not evidence of anything at all. Collapsing
    any pair of these produces either a reaped live request or a message that
    tells the reader something untrue.
    """

    OWNED = "owned"
    NOT_OWNED = "not_owned"
    NO_QUEUE = "no_queue"
    UNKNOWN = "unknown"


class _QueueOwnership:
    """Which jobs each project's queue still owns, asked at most once per sweep."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._cache: dict[str, set[str] | None] = {}
        #: Projects with no queue workflow at all — a different answer from
        #: an empty active set, and the reader of the row can tell.
        self._missing_queues: set[str] = set()

    async def owns(self, project_id: str, job_id: str) -> _Ownership:
        if project_id not in self._cache:
            self._cache[project_id] = await self._ask(project_id)
        owned = self._cache[project_id]
        if owned is None:
            return _Ownership.UNKNOWN
        if not owned and project_id in self._missing_queues:
            return _Ownership.NO_QUEUE
        return _Ownership.OWNED if job_id in owned else _Ownership.NOT_OWNED

    async def _ask(self, project_id: str) -> set[str] | None:
        handle = self._client.get_workflow_handle(queue_workflow_id(project_id))
        try:
            return set(await handle.query(ACTIVE_JOB_IDS_QUERY, result_type=list[str]))
        except Exception as exc:  # noqa: BLE001 — a four-outcome answer
            if is_workflow_not_found(exc):
                # No queue exists at all, so nothing is waiting to be drained.
                # That is an ANSWER, not a failure — and a different one from
                # "the queue is there and does not hold this job".
                self._missing_queues.add(project_id)
                return set()
            logger.warning(
                "Analysis queue for project %s did not answer: %s — its jobs "
                "are left alone this sweep",
                project_id, exc,
            )
            return None


@dataclass(frozen=True)
class _Verdict:
    """What one row deserves: which counter it belongs to, and whether to write.

    ``reason is None`` means "leave the row alone" — the counter then says why,
    so a sweep that touched nothing still explains itself. A reason present is
    the message the row will carry, which is the only reason writing is worth
    doing at all.
    """

    counter: str
    reason: str | None = None


@activity.defn
async def reconcile_analysis_jobs() -> AnalysisJobReconcileResult:
    """Close the rows whose analysis is demonstrably not coming back."""
    result = AnalysisJobReconcileResult()

    # Candidates first. An install with nothing open has nothing to reconcile,
    # and demanding a Temporal client to discover that would make the common
    # case fail for a reason that does not apply to it.
    jobs = await _open_jobs(
        settings.analysis_job_orphan_min_age_seconds,
        settings.analysis_job_reconciliation_batch_limit,
    )
    if not jobs:
        # Publish the zero too: a gauge left at its last non-zero value reports a
        # backlog that has already drained, which is the same class of lie as the
        # row this sweep exists to correct.
        _publish(result)
        logger.info("Analysis-job reconciliation: nothing open to reconcile")
        return result

    client = _resolve_temporal_client()
    if client is None:
        # The worker always sets the client before serving; its absence means a
        # misconfigured run. Fail loudly — a swallowed no-op would hide a broken
        # sweep forever, which is the shape of bug this sweep exists to catch.
        raise RuntimeError(
            "Temporal client unavailable — cannot reconcile analysis jobs",
        )

    queues = _QueueOwnership(client)
    threshold = settings.analysis_job_stall_attempt_threshold

    for job in jobs:
        result.examined += 1
        verdict = await _judge(client, queues, job, threshold)
        if verdict.reason is None:
            _bump(result, verdict.counter)
            continue
        if not await _close_job(job.id, verdict.reason):
            result.write_failed += 1
            continue
        _bump(result, verdict.counter)
        if len(result.affected_job_ids) < _MAX_IDS_IN_OUTPUT:
            result.affected_job_ids.append(job.id)
        logger.info("Closed analysis job %s: %s", job.id, verdict.reason)

    _publish(result)
    logger.info(
        "Analysis-job reconciliation: examined=%d reaped=%d stalled=%d "
        "running=%d queued=%d queue_unreachable=%d uncertain=%d write_failed=%d",
        result.examined, result.reaped, result.stalled, result.skipped_running,
        result.skipped_queued, result.queue_unreachable, result.uncertain,
        result.write_failed,
    )
    return result


def _publish(result: AnalysisJobReconcileResult) -> None:
    """Put the sweep's findings on ``/metrics`` so an alert can read them.

    The row the sweep writes is the truth, but it is a PULL surface — somebody
    has to open the page, which is exactly how the 2026-08-18 outage was found.
    These numbers are the same facts on a channel that can wake someone up.
    Best-effort by construction: a metrics registry problem must never fail a
    sweep whose whole job is to keep working when other things do not.

    **Being called at all is the fact the stamp records.** Every caller of this
    function has completed a pass — including the "nothing open" one, which is a
    successful sweep and not an absent one — while the path that cannot resolve a
    Temporal client RAISES and never arrives here. So "``_publish`` ran" and "a
    sweep finished" are the same event, and that is what makes the timestamp
    below trustworthy. Anyone adding a third caller has to keep that true.
    """
    try:
        analysis_jobs_open_beyond_floor.set(result.examined)
        for outcome, value in (
            ("reaped", result.reaped),
            ("stalled", result.stalled),
        ):
            if value:
                analysis_jobs_reconciled_total.labels(outcome=outcome).inc(value)
        for reason, value in (
            ("uncertain", result.uncertain),
            ("queue_unreachable", result.queue_unreachable),
            ("write_failed", result.write_failed),
        ):
            if value:
                analysis_jobs_reconcile_blind_total.labels(reason=reason).inc(value)
        # Last, so the stamp means "every number above is published", and so a
        # partial failure leaves it stale rather than claiming a pass that only
        # half happened. This is the only series here that can report the sweep's
        # own death: the others are refreshed BY a sweep, so a frozen exporter
        # keeps serving them unchanged and reads as health (measured 2026-09-10 —
        # nineteen days of a dead schedule under a green `absent()` alert).
        analysis_jobs_reconcile_last_success_timestamp_seconds.set(time.time())
    except Exception:  # noqa: BLE001 — never fail the sweep over telemetry
        logger.warning("Could not publish reconciliation metrics", exc_info=True)


def _bump(result: AnalysisJobReconcileResult, counter: str) -> None:
    setattr(result, counter, getattr(result, counter) + 1)


async def _judge(
    client: Client,
    queues: _QueueOwnership,
    job: AnalysisJob,
    stall_threshold: int,
) -> _Verdict:
    """Decide one row's fate. Pure decision — it writes nothing.

    Every branch here is a judgement about stamping a terminal state on
    somebody's analysis, so they are gathered in one exhaustive function rather
    than spread through the loop: that is what makes them auditable, and what
    lets each one be tested by name.
    """
    workflow_id = analysis_child_workflow_id(job.project_id, job.id)
    handle = client.get_workflow_handle(workflow_id)
    try:
        description = await handle.describe()
    except Exception as exc:  # noqa: BLE001 — absence is data, anything else is not
        if not is_workflow_not_found(exc):
            logger.warning(
                "Could not describe %s: %s — job %s left alone",
                workflow_id, exc, job.id,
            )
            return _Verdict("uncertain")
        return await _judge_a_missing_workflow(queues, job)

    status = description.status
    if status == WorkflowExecutionStatus.RUNNING:
        attempt = _pending_attempt(description)
        if attempt >= stall_threshold:
            return _Verdict("stalled", await _stall_reason(handle, attempt))
        return _Verdict("skipped_running")
    if status not in _CLOSED_STATUSES:
        # CONTINUED_AS_NEW, and anything Temporal adds later: a run that handed
        # off, not one that ended. Defaulting an unknown status to "gone" would
        # close live rows, so the default is the safe direction.
        return _Verdict("skipped_running")

    # ``status`` is Optional on the Temporal description, and the guard above only
    # proves it is not one of the open states. "ended" is the honest fallback for
    # both a None and a status this version does not know.
    name = _STATUS_NAMES.get(status, "ended") if status is not None else "ended"
    return _Verdict(
        "reaped",
        f"analysis workflow {name} without reporting its outcome "
        f"(run {description.run_id}).",
    )


async def _judge_a_missing_workflow(
    queues: _QueueOwnership, job: AnalysisJob,
) -> _Verdict:
    """No workflow by that id. Whether that is an orphan is the queue's to say.

    A queued request has no child workflow yet — the queue creates it at drain
    time — so absence alone proves nothing, and no age floor can separate the
    two cases (a backlog outlasts any floor).
    """
    ownership = await queues.owns(job.project_id, job.id)
    if ownership is _Ownership.UNKNOWN:
        return _Verdict("queue_unreachable")
    if ownership is _Ownership.OWNED:
        return _Verdict("skipped_queued")
    if ownership is _Ownership.NO_QUEUE:
        return _Verdict(
            "reaped",
            "queued analysis was lost: neither its workflow nor its project "
            "queue exists any more, so nothing was ever going to run it.",
        )
    return _Verdict(
        "reaped",
        "analysis ended without reporting: its workflow is no longer in "
        "Temporal (ended long enough ago to have aged out) and its project "
        "queue does not hold the job any more.",
    )


def _pending_attempt(description: WorkflowExecutionDescription) -> int:
    """How many times the current workflow task has been attempted.

    Attempt resets to 1 whenever a workflow task completes, so a high number is
    not "this run is slow" — it is "this run has not completed a single step
    since attempt 1". The counter lives on the raw describe response; a shape we
    cannot read reads as healthy (1), because guessing upwards would close live
    runs.
    """
    try:
        return int(description.raw_description.pending_workflow_task.attempt) or 1
    except Exception:  # noqa: BLE001 — unreadable shape reads as healthy
        return 1
