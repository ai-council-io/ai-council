"""Per-project analysis queue (one immortal workflow per project).

Two analyses of the same project must never run at once: they clone into the
same ``/clones/<project_id>`` container directory and write the same Neo4j /
Qdrant partitions, and ``prepare_project_root`` prunes whatever is not in the
repo set it was given. On 2026-07-09, twenty-seven analyses of one project were
triggered within five minutes (one per repository added through the UI); they
stole each other's GitLab token, and the one that survived — carrying a stale
13-repo snapshot — deleted the other thirteen repositories' clones and graph
data while reporting ``completed``.

This workflow serialises them. Every trigger (manual, the repo add/remove
auto-trigger, the nightly sweep, the push-to-main poll) signals the project's
queue instead of starting ``AnalyzeProjectWorkflow`` directly.

Shape
-----
Modelled on :mod:`orchestrator_service.workflows.apoc_export_debouncer`, the
repo's proven per-project signal-driven workflow: ``signal_with_start`` +
``id_conflict_policy=USE_EXISTING`` to enqueue, ``wait_condition`` while idle,
``continue_as_new`` to rotate history, and a workflow-level ``except`` so one
bad analysis cannot kill the queue.

Late resolve
------------
A queued request carries only what was ASKED (:class:`AnalysisRequestSpec`).
The project's repository set and forge identity are read by
``resolve_analyze_input`` at the moment the request is DRAINED, so a request
that waited behind twenty-five others still analyses the project that exists
now. That is what makes N sequential runs honest rather than N runs against
snapshots that delete each other's data.

Nondeterminism policy
---------------------
This workflow deliberately does NOT declare
``failure_exception_types=[NondeterminismError]``. It is long-lived and holds
user requests, so it belongs to the same class as ``task_lifecycle`` /
``dev_server``: keep Temporal's default infinite retry, which lets a worker
rollback resume it, rather than dropping the queue on the floor. The price is
that a nondeterministic edit would zombie it (the 2026-07-08 incident class),
so a replay fixture guards this file — see
``tests/unit/test_orchestrator/test_workflow_replay.py``. Any future change to
the drain loop must be gated on an input field or ``workflow.patched``.
"""
from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import is_cancelled_exception
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.resolve_analyze_input import (
        ResolvedAnalyzeInput,
        resolve_analyze_input,
    )
    from orchestrator_service.activities.update_progress import update_job_progress
    from orchestrator_service.analysis_request import (
        ACTIVE_JOB_IDS_QUERY,
        ENQUEUE_SIGNAL,
        MAIN_POLL_RETRY_SHA_QUERY,
        QUEUE_WORKFLOW_TYPE,
        AnalysisQueueInput,
        AnalysisRequestSpec,
        AnalyzeProjectInput,
        analysis_child_workflow_id,
    )
    from orchestrator_service.workflows.analyze_project import AnalyzeProjectWorkflow

# A full analysis of a large multi-repo tree can legitimately run long. Bounds
# one hung analysis, not the queue (moved here from ``nightly_analysis``, which
# used to own the child).
_CHILD_ANALYSIS_TIMEOUT = timedelta(hours=6)

# History rotation. Each drain records a handful of events, so a project that
# is analysed every few minutes all day rotates roughly once a day.
_MAX_DRAINS_BEFORE_CAN = 50

# The resolve step reads one state-service row; retry transient failures rather
# than failing a queued analysis over a blip. A deleted project comes back as
# DATA (``project_gone``), not as an exception, so it is not retried.
_RESOLVE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
_PROGRESS_RETRY = RetryPolicy(maximum_attempts=3)


# ADR-047 patch id for enqueue-time coalescing. Exported so the replay-fixture generator
# asserts the marker by the same name the workflow records, rather than by a twin literal.
COALESCE_PATCH = "analysis-queue-coalesce"
COALESCE_LAYER_REFRESH_PATCH = "analysis-queue-coalesce-layer-refresh"
COALESCE_MAIN_POLL_PATCH = "analysis-queue-coalesce-main-poll"
_CANCELLED_WHILE_QUEUED = "cancelled while queued"


def _is_whole_project(spec: AnalysisRequestSpec) -> bool:
    """Whether ``spec`` asks for the whole project as it will be when it runs."""
    return (
        spec.mode == "full"
        and not spec.layers
        and not spec.changed_files
        and not spec.commit_sha
    )


def _is_unpinned_layer_refresh(spec: AnalysisRequestSpec) -> bool:
    return spec.mode == "hot" and not spec.layers and not spec.changed_files and not spec.commit_sha


def _is_main_poll(spec: AnalysisRequestSpec) -> bool:
    """A poll reports the observed SHA but prepares the branch tip at drain time."""
    sha = spec.commit_sha or ""
    return (
        spec.mode == "hot"
        and not spec.layers
        and not spec.changed_files
        and not spec.requester_user_id
        and bool(sha)
        and spec.request_key == f"poll-{sha[:8]}"
    )


@workflow.defn(name=QUEUE_WORKFLOW_TYPE)
class AnalysisQueueWorkflow:
    """FIFO queue of analyses for one project. Never completes; only rotates."""

    def __init__(self) -> None:
        self._pending: list[AnalysisRequestSpec] = []
        # ``request_key -> job_id`` of every request that is pending OR
        # currently draining. Held so a re-fire of the same trigger collapses,
        # released on terminal state — mirroring the workflow-id collision this
        # replaces. It maps to the OWNING job rather than being a bare set of
        # keys, because the two things that collide on a key are not the same:
        # a DIFFERENT job is a duplicate to drop, while the SAME job is an
        # activity retry re-delivering its own request and must be a no-op.
        self._active_keys: dict[str, str] = {}
        # Jobs cancelled while still queued.
        self._cancelled: set[str] = set()
        self._latest_poll_job_id = ""
        self._main_poll_retry_sha = ""

    # ------------------------------------------------------------------
    # Signals / queries
    # ------------------------------------------------------------------

    @workflow.signal(name=ENQUEUE_SIGNAL)
    async def enqueue(self, spec: AnalysisRequestSpec) -> None:
        """Append a request, unless something already queued answers it.

        Two independent reasons a request does not reach ``_pending``, and they answer
        different questions:

        * its ``request_key`` is already in flight — a repeat of the SAME trigger. Manual runs
          and the auto-trigger pass a unique ``job_id`` as the key, so they never collide here;
          only the sweeps pass a stable key (``nightly-<day>`` / ``poll-<sha8>``).
        * an equivalent request is already WAITING and will answer this one too (ADR-099).
          This one does NOT care about the key: it reads what the request ASKS FOR.

        The second is why "N user actions produce N analyses" is no longer written here.
        """
        owner = self._active_keys.get(spec.request_key)
        if owner == spec.job_id:
            # The SAME request re-delivered — an activity retry after a worker
            # restart re-signals with the identical job. Marking it cancelled
            # would report a running analysis as cancelled AND free the nightly
            # sweep's semaphore slot early, letting another same-owner analysis
            # mint the GitLab token concurrently.
            workflow.logger.info(
                "Analysis queue %s: re-enqueue of in-flight job=%s ignored",
                spec.project_id, spec.job_id,
            )
            return
        if owner is not None:
            workflow.logger.info(
                "Analysis queue %s: dropping duplicate request_key=%s "
                "(job=%s, held by job=%s)",
                spec.project_id, spec.request_key, spec.job_id, owner,
            )
            # Do not leave the duplicate's job row stuck in PENDING forever.
            await self._mark_job(
                spec.job_id, "cancelled",
                error=f"duplicate request ({spec.request_key})",
            )
            return
        # A whole-project analysis ALREADY WAITING answers this request too, so asking for a
        # second one analyses the same tree twice. Guarded because it adds a command to a live
        # path (ADR-047 rule 1); the fixture is ``analysis_queue_coalesce.json``.
        if workflow.patched(COALESCE_PATCH):
            covering = self._covering_request(spec)
            if covering is not None:
                workflow.logger.info(
                    "Analysis queue %s: job=%s covered by queued job=%s",
                    spec.project_id, spec.job_id, covering.job_id,
                )
                await self._mark_job(
                    spec.job_id, "cancelled",
                    error=f"covered by queued job {covering.job_id}",
                )
                return
        self._accept_request(spec)

    def _accept_request(self, spec: AnalysisRequestSpec) -> None:
        self._active_keys[spec.request_key] = spec.job_id
        self._pending.append(spec)
        if _is_main_poll(spec):
            self._latest_poll_job_id = spec.job_id
            self._main_poll_retry_sha = ""

    def _covering_request(self, spec: AnalysisRequestSpec) -> AnalysisRequestSpec | None:
        """A request already WAITING that will answer ``spec`` as well, or None.

        Unpinned work reads the project at drain time. An explicit layer refresh covers
        an identical refresh from the same requester, with the same credential fallback.
        Main polls cover only other main polls. File-scoped and explicitly pinned
        requests keep their own runs.

        A RUNNING analysis covers nothing and is not consulted: ``_pending`` holds only what is
        still waiting, and a run that already resolved the project read it before this request
        existed. That is the whole reason the check is here and not in the drain loop.

        This reverses one line of ADR-052 on purpose. "N clicks -> N honest analyses" was written
        when the queue could not tell what a request asked for; production measured the cost on
        2026-09-17, where 21 analyses of one project in a day resolved to the same head eleven
        times. The covered job is marked ``cancelled`` naming the job that covers it, so the
        person who clicked reads where their answer went.
        """
        if _is_whole_project(spec):
            return next((queued for queued in self._pending if _is_whole_project(queued)), None)
        if _is_main_poll(spec) and workflow.patched(COALESCE_MAIN_POLL_PATCH):
            return next((q for q in self._pending if _is_main_poll(q) and q.job_id not in self._cancelled), None)
        if _is_unpinned_layer_refresh(spec) and workflow.patched(COALESCE_LAYER_REFRESH_PATCH):
            return next((queued for queued in self._pending if (
                _is_unpinned_layer_refresh(queued)
                and queued.requester_user_id == spec.requester_user_id
            )), None)
        return None

    @workflow.signal
    async def cancel_request(self, job_id: str) -> None:
        """Drop a still-queued request. A running child is cancelled by id.

        A request still waiting leaves the queue immediately — an operator
        reading ``pending_keys`` must never see a phantom entry — and its key is
        released so the same trigger can be re-requested. If it has already been
        picked up for draining, it is remembered instead and the drain skips it.
        """
        waiting = [spec for spec in self._pending if spec.job_id == job_id]
        if not waiting:
            # Either it is already draining (the drain re-checks this set) or
            # its enqueue has not arrived yet (signals can be reordered).
            self._cancelled.add(job_id)
            return

        self._pending = [spec for spec in self._pending if spec.job_id != job_id]
        for spec in waiting:
            self._release_key(spec)
            await self._mark_job(
                spec.job_id, "cancelled", error=_CANCELLED_WHILE_QUEUED,
            )

    @workflow.query
    def pending_keys(self) -> list[str]:
        """Request keys waiting to drain — observability and tests."""
        return [spec.request_key for spec in self._pending]

    @workflow.query(name=ACTIVE_JOB_IDS_QUERY)
    def active_job_ids(self) -> list[str]:
        """Every job this queue still owns — waiting OR currently draining.

        The authority the reconciliation sweep needs. A job row can be
        legitimately non-terminal with no analysis workflow behind it: its
        request is queued behind others (the child is created only at drain
        time), or the queue is between stamping ``running`` and starting the
        child. Age cannot separate that from an abandoned row — a backlog
        outlasts any floor — so the sweep asks the queue instead, and a job
        named here is never reaped.

        ``pending_keys`` cannot answer it: a sweep's request key is
        ``nightly-<day>``, not its job id. This reads ``_active_keys``, whose
        VALUES are job ids and which is held for exactly the window in
        question — from enqueue to terminal state.

        A query adds no command to the history, so this is replay-safe by
        construction (ADR-047 rule 5).
        """
        return sorted(set(self._active_keys.values()))

    @workflow.query(name=MAIN_POLL_RETRY_SHA_QUERY)
    def main_poll_retry_sha(self) -> str:
        """Return the observed SHA if the latest automatic poll needs a retry."""
        return self._main_poll_retry_sha

    # ------------------------------------------------------------------
    # Drain loop
    # ------------------------------------------------------------------

    @workflow.run
    async def run(self, inp: AnalysisQueueInput) -> None:
        # NEVER assign over ``self._pending``. Every enqueue is a
        # signal-with-start, and Temporal runs a signal handler delivered WITH
        # the start BEFORE this body — so the request that created the queue is
        # already in ``self._pending`` (and its key in ``self._active_keys``).
        # Overwriting them silently dropped that first request and left its job
        # in PENDING forever. Requests carried across ``continue_as_new`` are
        # older than any signal landing on the new run, so they go in FRONT.
        carried = list(inp.pending)
        self._pending = carried + self._pending
        for spec in carried:
            self._active_keys.setdefault(spec.request_key, spec.job_id)
        self._cancelled |= set(inp.cancelled)
        self._restore_main_poll_state(inp)

        drains = 0
        while drains < _MAX_DRAINS_BEFORE_CAN:
            await workflow.wait_condition(lambda: bool(self._pending))
            await self._drain_queued_request(self._pending.pop(0))
            drains += 1

        # Both signal handlers may be mid-activity (they mark a dropped
        # duplicate / a cancelled request). Rotating under them would abandon
        # that write and log an "unfinished handler" warning.
        await workflow.wait_condition(workflow.all_handlers_finished)

        # Rotate. No child is running here — children are awaited inside
        # ``_drain_one`` — so ``_pending`` is the complete remaining work.
        # Signals delivered during the rotation are buffered by Temporal and
        # redelivered to the successor run. ``_cancelled`` rides along: a cancel
        # whose enqueue has not landed yet must not be forgotten by the rotation.
        workflow.continue_as_new(
            AnalysisQueueInput(
                project_id=inp.project_id,
                pending=self._pending,
                cancelled=sorted(self._cancelled),
                latest_poll_job_id=self._latest_poll_job_id,
                main_poll_retry_sha=self._main_poll_retry_sha,
            ),
        )

    def _restore_main_poll_state(self, inp: AnalysisQueueInput) -> None:
        if self._latest_poll_job_id:
            return  # A poll received with the start is newer than the carried state.
        self._latest_poll_job_id = inp.latest_poll_job_id or next(
            (spec.job_id for spec in reversed(inp.pending) if _is_main_poll(spec)), "",
        )
        self._main_poll_retry_sha = inp.main_poll_retry_sha

    async def _drain_queued_request(self, spec: AnalysisRequestSpec) -> None:
        retry_poll = False
        try:
            retry_poll = await self._drain_one(spec)
        except Exception as exc:  # noqa: BLE001 — one bad analysis must not kill the queue
            workflow.logger.error(
                "Analysis queue %s: analysis failed for job=%s: %s",
                spec.project_id, spec.job_id, exc,
                exc_info=True,
            )
            retry_poll = not is_cancelled_exception(exc)
        finally:
            # A newer accepted poll owns the outcome even if it was cancelled while waiting.
            if (
                retry_poll
                and spec.job_id == self._latest_poll_job_id
                and spec.job_id not in self._cancelled
            ):
                self._main_poll_retry_sha = spec.commit_sha or ""
            self._release_key(spec)
            self._cancelled.discard(spec.job_id)

    def _release_key(self, spec: AnalysisRequestSpec) -> None:
        """Free ``spec``'s dedup key, but only if it still owns it."""
        if self._active_keys.get(spec.request_key) == spec.job_id:
            del self._active_keys[spec.request_key]

    async def _drain_one(self, spec: AnalysisRequestSpec) -> bool:
        """Run one analysis and report whether it failed in a way a poll can retry."""
        if spec.job_id in self._cancelled:
            workflow.logger.info(
                "Analysis queue %s: job=%s cancelled before it started",
                spec.project_id, spec.job_id,
            )
            await self._mark_job(spec.job_id, "cancelled", error=_CANCELLED_WHILE_QUEUED)
            return False

        # LATE RESOLVE — read the project as it is now, not as it was when the
        # request was enqueued.
        resolved: ResolvedAnalyzeInput = await workflow.execute_activity(
            resolve_analyze_input,
            spec,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_RESOLVE_RETRY,
        )
        if resolved.project_gone:
            await self._mark_job(spec.job_id, "failed", error=resolved.error)
            return False

        # Re-check: the cancel signal may have landed while we resolved.
        if spec.job_id in self._cancelled:
            await self._mark_job(spec.job_id, "cancelled", error=_CANCELLED_WHILE_QUEUED)
            return False

        await self._mark_job(spec.job_id, "running", layer="starting")

        # And once more: a cancel landing during that stamp would otherwise be
        # lost — ``cancel_analysis``'s own child-cancel hits NOT_FOUND because
        # the child does not exist yet, so this is the only check that can catch
        # it. Without it the user cancels and the analysis runs to completion.
        if spec.job_id in self._cancelled:
            await self._mark_job(spec.job_id, "cancelled", error=_CANCELLED_WHILE_QUEUED)
            return False

        return await self._execute_analysis_child(spec, resolved.input)

    async def _execute_analysis_child(
        self, spec: AnalysisRequestSpec, inp: AnalyzeProjectInput,
    ) -> bool:
        # Deterministic child id: ``cancel_analysis`` rebuilds it from the job
        # row alone, which is what lets cancellation survive an orchestrator
        # restart (the old in-memory job→workflow map did not).
        child_id = analysis_child_workflow_id(spec.project_id, spec.job_id)
        result = await workflow.execute_child_workflow(
            AnalyzeProjectWorkflow.run,
            inp,
            id=child_id,
            task_queue=workflow.info().task_queue,
            execution_timeout=_CHILD_ANALYSIS_TIMEOUT,
            parent_close_policy=ParentClosePolicy.ABANDON,
        )
        return result.status in ("failed", "completed_with_errors")

    async def _mark_job(
        self, job_id: str, status: str, *, layer: str = "", error: str = "",
    ) -> None:
        """Best-effort job-status write; a failure must not stall the queue."""
        if not job_id:
            return
        try:
            await workflow.execute_activity(
                update_job_progress,
                args=[job_id, status, layer, 0.0, error, ""],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=_PROGRESS_RETRY,
            )
        except Exception:  # noqa: BLE001 — status reporting is not the job
            workflow.logger.warning(
                "Analysis queue: could not mark job=%s as %s", job_id, status,
            )
