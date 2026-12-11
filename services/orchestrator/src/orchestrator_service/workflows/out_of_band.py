"""Dispatching to workers WE DO NOT DEPLOY — bounding the wait for them, and naming them.

Most activities go to a queue served by a container in our own compose stack, and
waiting indefinitely for one is right: if `analysis-worker` is down the whole
install is down, and a workflow that patiently resumes when it returns beats one
that fails an analysis over a ten-second rolling restart.

Two queues are not like that. They are served by workers deployed **out of
band**, by hand, on machines we do not control:

* a source's scan worker — the source names its queue and says where its worker
  lives (``source_scan.ScanRoute``), and the caller passes that on as a
  :class:`WorkerRemedy`.
* ``ai-council-agent-jobs`` — the agent-job-worker, which runs on the HOST rather
  than in the compose stack (it shares a staging directory with the containers).

For those, "nobody is polling" is a routine state, not an outage — and it is
where a missing bound turns into a silent hang, because **an absent worker fails
nothing**. Temporal cannot fail a task against a worker that is not there; it
just queues it. `start_to_close_timeout` does not help: it starts counting only
once a worker has TAKEN the task.

Measured 2026-08-10: an analysis sat with ``describe_scan_worker`` in state
``Scheduled`` for over an hour against an offline ``dotnet-fw`` box, and would
have sat there until the workflow expired four hours in. Note the irony — a
worker that is present but too OLD to have the activity fails in milliseconds,
because it is polling. Absence was the case the code handled worst.

Hence :func:`execute_out_of_band_activity`. It is not a convenience wrapper: it
exists so the bound cannot be forgotten at a call site, which is what happened.
``tests/unit/test_orchestrator/test_out_of_band_dispatch.py`` fails the build if
a dispatch to a non-stack queue bypasses it.

## When nobody came, the failure says whose worker is missing

The bound turned a hang into a failure, and the failure arrived in Temporal's words —
``activity ScheduleToStart timeout`` on a real server, ``Timeout`` on the test server —
which name the mechanism and not the remedy. Measured 2026-09-15: every ticket source on
the stand read exactly that for four days while the host agent-job-worker was down, and
the review groups and the second pass each kept a private sentence for the same fact.

So the helper re-raises that one failure as an ``ApplicationError`` of type
:data:`UNREACHED_ERROR_TYPE`, worded by :func:`unreached_reason`: which queue, which
job, whose worker, and what to do. The naming lives here because this is the only
place that knows the queue; every caller rendering a failure through
``activity_reason``/``human_reason`` gets the sentence without being told. Temporal's
``ActivityError`` stays on ``__cause__``, and :func:`is_unreached` still answers the
question callers branch on.

What that does NOT change: the command sequence. Only the type and text of an exception
every caller already catches or propagates, so histories recorded before it replay
unchanged. Pinned by ``test_an_unreached_job_names_its_worker.py``.

## A worker too old to have the job is a third fact

A worker that polls and lacks the activity runs a release older than this orchestrator.
Temporal fails the task at once (``NotFoundError``, "is not registered on this worker"), and
to a caller that is a job that failed — one that counts attempts spends them on a worker that
can never run it. The helper re-raises it as :data:`OUT_OF_DATE_ERROR_TYPE`, worded by
:func:`out_of_date_reason`; :func:`is_out_of_date` answers the question. Met first by the
knowledge review (ADR-195, KC-2.4): a new host job meets every installation whose
orchestrator is updated before its host worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, TimeoutType
from temporalio.exceptions import TimeoutError as TemporalTimeoutError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_job_contract import (
        ACCOUNT_LIMIT_ERROR_TYPE,
        AGENT_JOB_CONTRACT_TOO_NEW,
        AGENT_JOB_QUEUE,
    )
    from ai_council_shared.analysis_contract import ANALYSIS_WORKER_QUEUE

    from orchestrator_service.failure_messages import activity_reason

#: Queues served by a worker that ships WITH the stack, where waiting through an
#: outage is the correct behaviour and no pickup bound belongs.
#:
#: Adding a queue here is a claim that its worker is deployed by
#: ``docker compose up``. If it is not, the claim is wrong and the gate test's
#: refusal is the point — see the module docstring.
IN_STACK_QUEUES = frozenset({
    ANALYSIS_WORKER_QUEUE,
})

@dataclass(frozen=True)
class WorkerRemedy:
    """What to tell a person about a queue's worker, said by the caller that knows where it lives.

    ``worker`` names the kind ("scan worker"); ``not_polling`` is one clause, no subject, for a
    queue nobody polls; ``out_of_date`` is a sentence for a worker that took a job it does not
    have. A dispatch without one gets the generic sentences below, which still name the queue.
    """

    worker: str
    not_polling: str
    out_of_date: str


#: How long an out-of-band dispatch waits for SOMEONE to pick it up.
#:
#: One minute: long enough to ride out a worker restart, so a blameless blip does
#: not fail a run; short enough that "nobody is there" becomes a verdict instead
#: of a hang. A live worker answers far inside it even while busy — these workers
#: take the SDK's default activity concurrency, so executing a thirty-minute scan
#: does not stop them polling.
#:
#: Deliberately a ``schedule_to_start`` bound, not ``schedule_to_close``: it caps
#: the QUEUE wait only and leaves each activity its own execution budget, which
#: for an ingest or a distill is twenty minutes.
OUT_OF_BAND_PICKUP_BUDGET = timedelta(seconds=60)

#: The ``ApplicationError.type`` of a job that reached no worker. Code that must branch
#: on the fact reads this type, or :func:`is_unreached` — never the sentence.
UNREACHED_ERROR_TYPE = "OutOfBandUnreached"

#: The ``ApplicationError.type`` of a job a worker took and does not have — the worker runs an
#: older release. Branch on it through :func:`is_out_of_date`.
OUT_OF_DATE_ERROR_TYPE = "OutOfBandWorkerOutOfDate"

#: The ``ApplicationError.type`` Temporal's own worker core fails a running activity with when the
#: worker is told to stop and the activity outlives the graceful window (sdk-core
#: ``worker_shutdown_failure``: "Worker is shutting down and this activity did not complete in
#: time"). Retryable by Temporal, but a job dispatched once reads it as the job's failure unless it
#: asks :func:`is_worker_shutdown`.
WORKER_SHUTDOWN_ERROR_TYPE = "WorkerShutdown"

#: What the Temporal SDK's worker fails a task with when the activity is not registered on it
#: (``temporalio/worker/_activity.py``), and the words that tell that case from another
#: ``NotFoundError`` an activity might raise itself.
_SDK_NOT_REGISTERED_TYPE = "NotFoundError"
_SDK_NOT_REGISTERED_WORDS = "is not registered on this worker"

#: Patch id gating a job token minted before EACH out-of-band dispatch instead of once for a
#: whole run of them (2026-09-17, ADR-047 rule 1). Shared by every workflow that made the
#: change, because it is one change: a history recorded before it minted once and must
#: replay that way, and a marker is per execution, so one id cannot collide across them.
JOB_TOKEN_PER_DISPATCH_PATCH = "job-token-per-dispatch"

#: What a job token must outlive BEYOND the dispatch's own worst case.
#:
#: The worst case below starts counting when the dispatch is scheduled; the token starts
#: ageing when it is minted, one workflow task earlier. Normally milliseconds apart — but a
#: worker restart between the two tasks puts minutes there, and the job's last MCP call can
#: land a moment after Temporal already counts the attempt as over. Five minutes covers
#: both without turning the token into a long-lived credential.
JOB_TOKEN_MARGIN = timedelta(minutes=5)

#: Temporal's own default for ``RetryPolicy.maximum_interval`` when a policy leaves it
#: unset: one hundred times the initial interval.
_DEFAULT_MAXIMUM_INTERVAL_FACTOR = 100


def dispatch_worst_case(
    *,
    start_to_close: timedelta,
    retry_policy: RetryPolicy,
    pickup: timedelta = timedelta(),
) -> timedelta:
    """The longest one dispatch can take, from scheduled to the end of its last attempt.

    Every attempt may wait ``pickup`` for a worker (Temporal applies ``schedule_to_start`` per
    attempt; an in-stack dispatch has none) and then run its full ``start_to_close``, with the
    retry backoff between attempts — ``initial_interval * backoff_coefficient ** n``, capped at
    ``maximum_interval`` (Temporal's own 100x the initial interval when unset).

    A policy with unlimited attempts has no worst case; that is refused here rather than papered
    over with a large number.
    """
    attempts = retry_policy.maximum_attempts
    if attempts <= 0:
        raise ValueError(
            "a dispatch retried an unlimited number of times has no worst case — give it a "
            "maximum_attempts",
        )
    initial = retry_policy.initial_interval or timedelta(seconds=1)
    ceiling = retry_policy.maximum_interval or initial * _DEFAULT_MAXIMUM_INTERVAL_FACTOR
    backoff = sum(
        (
            min(initial * (retry_policy.backoff_coefficient ** n), ceiling)
            for n in range(attempts - 1)
        ),
        timedelta(),
    )
    return attempts * (pickup + start_to_close) + backoff


def job_token_ttl_seconds(
    *,
    start_to_close: timedelta,
    retry_policy: RetryPolicy,
    pickup: timedelta = OUT_OF_BAND_PICKUP_BUDGET,
) -> int:
    """How long a token handed to ONE out-of-band dispatch must stay valid, in seconds.

    DERIVED from the dispatch it rides on, so the caller passes the same
    ``start_to_close`` and ``retry_policy`` objects it hands to
    :func:`execute_out_of_band_activity` — one expression of the budget, two uses. A
    lifetime written as its own number is a second cap on the same job, and the shorter one
    wins silently: on 2026-09-15 a 30-minute token under 20-minute batches retried once cost
    ~290 distillations "MCP tools not authenticated".

    The job can hold the token for the dispatch's worst case (:func:`dispatch_worst_case`,
    the queue wait counted per attempt), and then :data:`JOB_TOKEN_MARGIN`. A policy with
    unlimited attempts has no worst case, so no finite token covers it.
    """
    worst = dispatch_worst_case(
        start_to_close=start_to_close, retry_policy=retry_policy, pickup=pickup,
    )
    return int((worst + JOB_TOKEN_MARGIN).total_seconds())


async def execute_out_of_band_activity(
    activity: Any,  # noqa: ANN401 — passthrough to workflow.execute_activity
    *args: Any,  # noqa: ANN401 — passthrough
    task_queue: str,
    remedy: WorkerRemedy | None = None,
    **options: Any,  # noqa: ANN401 — passthrough
) -> Any:  # noqa: ANN401 — the activity's own return type, decoded by the SDK
    """``workflow.execute_activity`` with the pickup bound already applied.

    Use for every dispatch to a queue served by a worker outside the compose
    stack. Pass the activity's own ``start_to_close_timeout`` as usual; this adds
    the ``schedule_to_start_timeout`` that makes an absent worker fail with a
    message instead of waiting for hours.

    A caller that needs a different pickup budget may pass
    ``schedule_to_start_timeout`` explicitly and it is respected — the default is
    what must not be *forgotten*, not something to be prevented.

    A job nobody took is re-raised by :func:`unreached_error`; every other failure
    propagates exactly as Temporal raised it, because a worker that took the job
    has already written the only sentence worth reading. ``remedy`` is what the
    caller knows about the queue's worker, and both sentences use it.
    """
    options.setdefault("schedule_to_start_timeout", OUT_OF_BAND_PICKUP_BUDGET)
    try:
        return await workflow.execute_activity(
            activity, *args, task_queue=task_queue, **options,
        )
    except ActivityError as exc:
        if is_unreached(exc):
            raise unreached_error(
                exc, task_queue=task_queue, waited=options["schedule_to_start_timeout"],
                remedy=remedy,
            ) from exc
        if is_out_of_date(exc):
            raise out_of_date_error(exc, task_queue=task_queue, remedy=remedy) from exc
        raise


def unreached_reason(
    task_queue: str, activity: str, waited: timedelta, remedy: WorkerRemedy | None = None,
) -> str:
    """What a person reads when a job reached no worker: whose worker, and what to do.

    Three shapes, and the last one is not a fallback to Temporal's words: a queue added
    after this was written still gets a true sentence naming it. The same naming is
    rendered for System Health by the ``JobNotPickedUp`` rule
    (``infrastructure/configs/prometheus-rules/workflows.yml``).
    """
    seconds = int(waited.total_seconds())
    if task_queue == AGENT_JOB_QUEUE:
        return (
            f"no agent-job-worker took {activity} within {seconds} s — the host "
            f"agent-job-worker is not running; start it on the Council host "
            f"(docs/agent-job-worker-deploy.md)"
        )
    if remedy is not None:
        return (
            f"no {remedy.worker} took {activity} on '{task_queue}' within {seconds} s — "
            f"{remedy.not_polling}"
        )
    return (
        f"no worker took {activity} on '{task_queue}' within {seconds} s — nothing "
        f"is polling that queue"
    )


def out_of_date_reason(
    task_queue: str, activity: str, remedy: WorkerRemedy | None = None,
) -> str:
    """What a person reads when a worker took a job it does not have: whose worker, what to do."""
    if task_queue == AGENT_JOB_QUEUE:
        return (
            f"the agent-job-worker that took {activity} does not have it — it runs a release "
            f"older than this orchestrator; restart it from this release "
            f"(docs/agent-job-worker-deploy.md)"
        )
    if remedy is not None:
        return (
            f"the {remedy.worker} on '{task_queue}' that took {activity} does not have it — "
            f"{remedy.out_of_date}"
        )
    return (
        f"the worker on '{task_queue}' that took {activity} does not have it — it runs a "
        f"release older than this orchestrator"
    )


def out_of_date_error(
    exc: ActivityError, *, task_queue: str, remedy: WorkerRemedy | None = None,
) -> ApplicationError:
    """The failure a caller receives for a job its worker does not have: typed, worded, caused.

    A worker that refused the job by its contract wrote the sentence itself — which contract it
    speaks, which one it was sent, what to update — and that sentence is kept.
    """
    error = ApplicationError(
        _contract_refusal(exc) or out_of_date_reason(task_queue, exc.activity_type, remedy),
        type=OUT_OF_DATE_ERROR_TYPE,
        non_retryable=True,
    )
    error.__cause__ = exc
    return error


def probe_failure(queue: str, remedy: WorkerRemedy, exc: BaseException) -> ApplicationError:
    """Why a route's worker could not be used, from the way its probe failed.

    Three answers, in this order: nobody polled, so the worker is ABSENT and the dispatch
    helper's sentence already says whose worker that is (ADR-097); the worker refused in its own
    words (ADR-237); or it answered but is older than this release (ADR-047's preflight).
    """
    if is_unreached(exc):
        return ApplicationError(f"{activity_reason(exc)}.", non_retryable=True)
    if not is_out_of_date(exc) and (refusal := worker_refusal_message(queue, exc)):
        return ApplicationError(refusal, non_retryable=True)
    return ApplicationError(
        f"scan worker on queue '{queue}' did not answer the version probe ({activity_reason(exc)}) "
        f"— its build predates this release and cannot run scans. {remedy.out_of_date}",
        non_retryable=True,
    )


def is_out_of_date(exc: BaseException) -> bool:
    """Whether a worker TOOK the task and cannot do it as sent — an older release.

    Recognised three ways, walking the cause chain: the :data:`OUT_OF_DATE_ERROR_TYPE` the helper
    raises; the SDK's own failure for an activity the worker does not have — matched on its type
    AND its words, because an activity may raise a ``NotFoundError`` of its own about something it
    looked for; and the worker's refusal of a job whose contract is newer than its own
    (`AGENT_JOB_CONTRACT_TOO_NEW`). Either way the job did not run, and nothing it was asked about
    is to blame.
    """
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError) and (
            cause.type in (OUT_OF_DATE_ERROR_TYPE, AGENT_JOB_CONTRACT_TOO_NEW)
            or (
                cause.type == _SDK_NOT_REGISTERED_TYPE
                and _SDK_NOT_REGISTERED_WORDS in str(cause.message)
            )
        ):
            return True
        cause = cause.__cause__
    return False


def _contract_refusal(exc: BaseException) -> str:
    """The worker's own sentence when it refused the job by its contract; "" — it did not."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.type == AGENT_JOB_CONTRACT_TOO_NEW:
            return str(cause.message)
        cause = cause.__cause__
    return ""


def unreached_error(
    exc: ActivityError, *, task_queue: str, waited: timedelta, remedy: WorkerRemedy | None = None,
) -> ApplicationError:
    """The failure a caller receives for a job nobody took: typed, worded, caused.

    Public because a caller's tests have to fabricate exactly this shape — a test that
    builds a bare ``ActivityError`` instead would be testing a failure no workflow can
    receive any more.
    """
    error = ApplicationError(
        unreached_reason(task_queue, exc.activity_type, waited, remedy),
        type=UNREACHED_ERROR_TYPE,
        non_retryable=True,
    )
    error.__cause__ = exc
    return error


def worker_refusal_message(queue: str, exc: BaseException) -> str | None:
    """The words a probe's worker refused with, as one sentence for the job record, or ``None``.

    A relay with no off-host worker connected refuses the probe itself (ADR-237), and an old
    worker's build does the same. Those words are the cause; the "update the worker" remedy would
    send the reader to fix something that is not broken.
    """
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.non_retryable and cause.type:
            return f"scan worker on queue '{queue}' cannot take scans: {cause.message}"
        cause = cause.__cause__
    return None


def is_unreached(exc: BaseException) -> bool:
    """Whether this failure means NOBODY EVER TOOK the task.

    Lives here rather than in a workflow because it is a property of the
    out-of-band dispatch above, not of any one caller: the pickup bound this
    module applies is what turns "nobody is polling" into a failure at all, so
    the reading of that failure belongs beside it. Several workflows need the
    answer, and a private copy in each would be several rules for one question —
    the shape that drifts while each looks right in isolation.

    The distinction it draws is the one an operator acts on::

        unreached   the host worker is not running. Re-running changes nothing
                    until somebody starts it.
        anything    a worker took the task and the work failed. Re-running is
        else        exactly the right response.

    Recognised two ways, walking the cause chain: the :data:`UNREACHED_ERROR_TYPE`
    the helper raises, and Temporal's SCHEDULE_TO_START timeout underneath it. Matched
    on the type and the enum rather than on a message: the wording is ours in one case
    and Temporal's in the other, and either can change under a reader.
    """
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.type == UNREACHED_ERROR_TYPE:
            return True
        if (
            isinstance(cause, TemporalTimeoutError)
            and cause.type == TimeoutType.SCHEDULE_TO_START
        ):
            return True
        cause = cause.__cause__
    return False


def is_account_limit(exc: BaseException) -> bool:
    """Whether a worker TOOK the task and could not run it: its Claude account is at its limit.

    The third fact beside :func:`is_unreached` and :func:`is_out_of_date`, and like them it says
    the work did not happen rather than that it failed: nothing was answered and nothing refused,
    so a caller that counts attempts waits instead of spending one. The host runner raises it with
    :data:`ACCOUNT_LIMIT_ERROR_TYPE` (`agent_runner.account_limit_error`), read off the client's own
    fields (`claude_bridge.cli_limits`); matched on the type, walking the cause chain, never on the
    words — they are the vendor's and they move.
    """
    return _account_limit(exc) is not None


def account_limit_lifts_at(exc: BaseException) -> str:
    """When the client said the account's limit lifts (ISO-8601 UTC), or "" — not a limit, or a
    limit that named no reset. The failure's first detail (`agent_job_contract.account_limit_lifts`);
    a worker older than the detail sends none, and its caller waits as it did before."""
    limit = _account_limit(exc)
    if limit is None or not limit.details:
        return ""
    lifts = limit.details[0]
    return lifts if isinstance(lifts, str) else ""


def is_worker_shutdown(exc: BaseException) -> bool:
    """Whether the job was cut by its worker stopping — an operator restarting the host worker.

    The fourth fact beside :func:`is_unreached`, :func:`is_out_of_date` and :func:`is_account_limit`:
    nothing was answered and nothing refused, the job was ended from outside. A caller that counts
    attempts waits instead of spending one — between 2026-10-01 and 10-06 eight knowledge-review
    requests and five probes spent all three attempts on restarts and closed for good. Matched on
    :data:`WORKER_SHUTDOWN_ERROR_TYPE`, walking the cause chain. A worker killed outright (SIGKILL,
    OOM) never says this: Temporal reports its job by timeout, and that stays a failed attempt.
    """
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.type == WORKER_SHUTDOWN_ERROR_TYPE:
            return True
        cause = cause.__cause__
    return False


def _account_limit(exc: BaseException) -> ApplicationError | None:
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.type == ACCOUNT_LIMIT_ERROR_TYPE:
            return cause
        cause = cause.__cause__
    return None
