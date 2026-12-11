"""A job handed to a worker outside the stack that NOBODY took must say whose worker is missing.

Measured 2026-09-15: for four days every ticket source on the stand read
``activity ScheduleToStart timeout`` — Temporal's words for the one situation an operator
fixes in a minute, and not a hint of what to fix. The review groups and the second pass
each carried a private sentence for the same fact; the ticket sweep, the document sweep,
the contradiction judge and the branch-name dialog printed Temporal's.

So the sentence is minted where the fact is — ``execute_out_of_band_activity``, the one
place that knows which queue went unanswered — and every caller that renders a failure
through ``activity_reason``/``human_reason`` receives it without being told.

What this file does NOT cover: the 60-second production budget. The test server cannot
skip time while an activity task waits for a worker, so these runs pass a 1-second budget
explicitly — which the helper honours by contract — and the full budget is paid in real
time only by ``tests/integration/test_absent_scan_worker_is_named.py``.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest
from agent_job_worker.agent_runner import account_limit_error
from ai_council_shared.agent_job_contract import AGENT_JOB_QUEUE
from orchestrator_service.failure_messages import human_reason
from orchestrator_service.workflows import out_of_band
from orchestrator_service.workflows.source_scan import legacy_scan_route
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

_MAIN_QUEUE = "test-an-unreached-job-names-its-worker"

#: Short enough for the unit suite; the helper takes an explicit bound over its default.
_PICKUP = timedelta(seconds=1)


@workflow.defn
class _DispatchOnceWorkflow:
    """Send one job by name and report how its failure reads to a person."""

    @workflow.run
    async def run(self, queue: str, scan_flavor: str = "") -> list[str]:
        # A scan dispatch carries its source's remedy; the selection here is one recorded before
        # sources named their routes, so the legacy reader supplies it by flavor.
        remedy = legacy_scan_route({"flavor": scan_flavor}).remedy if scan_flavor else None
        try:
            await out_of_band.execute_out_of_band_activity(
                "run_ticket_distill",
                task_queue=queue,
                remedy=remedy,
                start_to_close_timeout=timedelta(seconds=30),
                schedule_to_start_timeout=_PICKUP,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        except Exception as exc:  # noqa: BLE001 — how the failure reads IS the subject
            verdict = (
                "unreached" if out_of_band.is_unreached(exc)
                else "out of date" if out_of_band.is_out_of_date(exc)
                else "account limit" if out_of_band.is_account_limit(exc)
                else "worker shutdown" if out_of_band.is_worker_shutdown(exc)
                else "reached"
            )
            return [human_reason(exc), verdict]
        return ["", "no failure"]


@activity.defn(name="run_ticket_distill")
async def _refusing_distill() -> None:
    """A worker that IS there, took the job, and failed it in its own words."""
    raise ApplicationError("the model refused the ticket", non_retryable=True)


_LIMIT_SAID = "You've hit your session limit · resets 8:30pm (Europe/Volgograd)"


@activity.defn(name="run_ticket_distill")
async def _limited_distill() -> None:
    """A worker that took the job and could not run it: its Claude account is at its limit —
    raised by the host runner's own producer, not a shape written here."""
    raise account_limit_error(_LIMIT_SAID)


_RESETS_AT = 1_792_494_000
_LIFTS = "2026-10-20T11:00:00+00:00"


@activity.defn(name="run_ticket_distill")
async def _limited_until_a_reset() -> None:
    """The same, with the reset the client named in its `rate_limit_event`."""
    raise account_limit_error(_LIMIT_SAID, _RESETS_AT)


@workflow.defn
class _LiftsWorkflow:
    """Send one job by name and report when its failure says the account's limit lifts."""

    @workflow.run
    async def run(self, queue: str) -> str:
        try:
            await out_of_band.execute_out_of_band_activity(
                "run_ticket_distill",
                task_queue=queue,
                start_to_close_timeout=timedelta(seconds=30),
                schedule_to_start_timeout=_PICKUP,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        except Exception as exc:  # noqa: BLE001 — what the failure says IS the subject
            return out_of_band.account_limit_lifts_at(exc)
        return "no failure"


@pytest.mark.asyncio
async def test_when_the_limit_lifts_crosses_from_the_worker_to_the_workflow() -> None:
    """The moment the client named travels as the failure's first detail, through Temporal's own
    encoding — written by the host runner's producer, read by the orchestrator's reader."""
    async def lifts(activity_fn: Callable[[], Awaitable[None]]) -> str:
        async with (
            await WorkflowEnvironment.start_time_skipping() as env,
            Worker(env.client, task_queue=_MAIN_QUEUE, workflows=[_LiftsWorkflow],
                   workflow_runner=UnsandboxedWorkflowRunner()),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=[activity_fn]),
        ):
            return await env.client.execute_workflow(
                _LiftsWorkflow.run, AGENT_JOB_QUEUE, id="lifts-once", task_queue=_MAIN_QUEUE,
                execution_timeout=timedelta(seconds=60),
            )

    assert await lifts(_limited_until_a_reset) == _LIFTS
    assert await lifts(_limited_distill) == "", "a limit that named no reset names no moment"
    assert await lifts(_refusing_distill) == "", "a job the worker failed is no account limit"


@activity.defn(name="run_something_else")
async def _another_job() -> None:
    """All an older worker has: the job it was built with, not the one it is handed."""


async def _dispatch(
    queue: str, *, served: bool = False, out_of_date: bool = False, limited: bool = False,
    scan_flavor: str = "",
) -> list[str]:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        workers = [
            Worker(
                env.client,
                task_queue=_MAIN_QUEUE,
                workflows=[_DispatchOnceWorkflow],
                # Declared in a test module, which the sandbox would re-import with pytest in
                # it. The subject is the helper's exception, not sandbox determinism.
                workflow_runner=UnsandboxedWorkflowRunner(),
            ),
        ]
        if served:
            workers.append(Worker(env.client, task_queue=queue, activities=[_refusing_distill]))
        if out_of_date:
            workers.append(Worker(env.client, task_queue=queue, activities=[_another_job]))
        if limited:
            workers.append(Worker(env.client, task_queue=queue, activities=[_limited_distill]))
        async with contextlib.AsyncExitStack() as stack:
            for worker in workers:
                await stack.enter_async_context(worker)
            return await env.client.execute_workflow(
                _DispatchOnceWorkflow.run,
                args=[queue, scan_flavor],
                id=f"dispatch-once-{queue}",
                task_queue=_MAIN_QUEUE,
                execution_timeout=timedelta(seconds=60),
            )


@pytest.mark.asyncio
async def test_a_worker_at_its_account_limit_is_told_from_one_that_failed_the_job() -> None:
    """The third fact beside «nobody took it» and «too old to have it»: the job did not run.

    A caller that counts attempts waits on it (the knowledge-review queue), so it must be told
    from a worker that ran the job and failed it — the control, which still reads «reached».
    """
    reason, verdict = await _dispatch(AGENT_JOB_QUEUE, limited=True)
    control_reason, control = await _dispatch(AGENT_JOB_QUEUE, served=True)

    assert verdict == "account limit", reason
    assert _LIMIT_SAID in reason and "did not run" in reason, reason
    assert control == "reached", control_reason


_STARTED = asyncio.Event()


@activity.defn(name="run_ticket_distill")
async def _long_distill() -> None:
    """A job still running when its worker is told to stop."""
    _STARTED.set()
    await asyncio.sleep(3600)


@pytest.mark.asyncio
async def test_a_job_its_worker_was_stopped_under_is_told_from_one_that_failed_the_job() -> None:
    """The fourth fact: the job was cut by its worker's shutdown — an operator restarting the
    host worker, not the job failing. Temporal's own failure, not a shape written here: sdk-core
    ends a running activity with ``WorkerShutdown`` once the graceful window passes. Between
    2026-10-01 and 10-06 eight knowledge-review requests and five probes spent all three attempts
    on it and closed for good."""
    _STARTED.clear()
    async with (
        await WorkflowEnvironment.start_local() as env,
        Worker(env.client, task_queue=_MAIN_QUEUE, workflows=[_DispatchOnceWorkflow],
               workflow_runner=UnsandboxedWorkflowRunner()),
    ):
        host = Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=[_long_distill],
                      graceful_shutdown_timeout=timedelta(milliseconds=200))
        running = asyncio.create_task(host.run())
        handle = await env.client.start_workflow(
            _DispatchOnceWorkflow.run, AGENT_JOB_QUEUE, id="shutdown-once",
            task_queue=_MAIN_QUEUE, execution_timeout=timedelta(seconds=60),
        )
        await asyncio.wait_for(_STARTED.wait(), timeout=30)
        await host.shutdown()
        await running
        reason, verdict = await handle.result()

    assert verdict == "worker shutdown", reason
    assert "WorkerShutdown" in reason, reason


@pytest.mark.asyncio
async def test_nobody_on_the_host_queue_names_the_host_worker() -> None:
    reason, verdict = await _dispatch(AGENT_JOB_QUEUE)

    assert verdict == "unreached", reason
    assert "agent-job-worker" in reason, reason
    assert "not running" in reason, reason
    assert "run_ticket_distill" in reason, reason
    # The reader is told what to DO, not only what happened.
    assert "start" in reason.lower(), reason
    # The words this replaces — all that four days of red ticket sources ever said.
    assert "ScheduleToStart" not in reason, reason


@pytest.mark.asyncio
@pytest.mark.parametrize("flavor", ["cli", "dotnet-fw"])
async def test_nobody_on_a_scan_queue_read_the_old_way_names_the_queue_and_its_remedy(
    flavor: str,
) -> None:
    """A scan sent by a selection recorded before sources named their routes.

    The source that wrote such a selection is not here to say what its worker is or where it
    lives, so the reader is told whose queue it is and the two things that silence any worker:
    it is not running, or it cannot reach this host. The words for a particular source's workers
    are that source's, travel in its route, and are checked with that source.
    """
    queue = f"ai-council-scan-{flavor}"
    remedy = legacy_scan_route({"flavor": flavor}).remedy
    reason, verdict = await _dispatch(queue, scan_flavor=flavor)

    assert verdict == "unreached", reason
    assert f"'{queue}'" in reason, reason
    assert remedy.not_polling in reason, reason
    assert "agent-job-worker" not in reason, reason
    for word in ("SonarQube", "sonarqube", "Windows", "INSTALL-WINDOWS", "scan-service-"):
        assert word not in reason, reason


@pytest.mark.asyncio
async def test_a_scan_queue_dispatched_without_a_remedy_is_not_guessed_from_its_name() -> None:
    """The queue's name is no longer read: what the worker is and where it lives is the caller's
    to say. Without a remedy even a scan-shaped queue gets the generic sentence."""
    reason, verdict = await _dispatch("ai-council-scan-cli")

    assert verdict == "unreached", reason
    assert "nothing is polling" in reason, reason
    assert "scan-service-cli" not in reason, reason


@pytest.mark.asyncio
async def test_a_queue_nobody_named_still_gets_a_sentence() -> None:
    """A third out-of-band queue added later must not fall back to Temporal's words."""
    reason, verdict = await _dispatch("ai-council-some-future-worker")

    assert verdict == "unreached", reason
    assert "ai-council-some-future-worker" in reason, reason
    assert "nothing is polling" in reason, reason
    assert "ScheduleToStart" not in reason, reason


@pytest.mark.asyncio
async def test_a_worker_that_took_the_job_keeps_its_own_words() -> None:
    """The control. Without it, a helper that rewrote EVERY failure into "not running" would
    pass the three above — and send an operator to start a worker that is already there."""
    reason, verdict = await _dispatch(AGENT_JOB_QUEUE, served=True)

    assert verdict == "reached", reason
    assert reason == "the model refused the ticket"


@pytest.mark.asyncio
async def test_a_worker_too_old_to_have_the_job_is_named_and_told_apart() -> None:
    """A worker that POLLS and lacks the activity: one that runs an older release.

    Temporal fails the task at once with its own words ("is not registered on this worker,
    available activities: …"), and a caller counting attempts would spend them on a worker that
    can never run the job — the knowledge review's requests would end failed for good the day the
    orchestrator updates before the host worker. It is neither absence nor a job that failed: the
    remedy is to restart the worker from this release.
    """
    reason, verdict = await _dispatch(AGENT_JOB_QUEUE, out_of_date=True)

    assert verdict == "out of date", reason
    assert "agent-job-worker" in reason, reason
    assert "run_ticket_distill" in reason, reason
    assert "older" in reason and "restart" in reason, reason
    assert "not running" not in reason, reason
