"""Where a dispatched run lives while it runs — one implementation for every service that dispatches.

Some work has no ceiling a caller can wait under: a review calls a model once per group, an import
of a knowledge bundle costs a fraction of a second per entry and grows with the bundle. Carrying
the answer back on the request's own connection put a cap on such work in every layer of the path
— nginx's generic ``/api/`` 60 s, a scoped location, the gRPC transport deadline, the HTTP client
of every MCP tool — and the shortest cap wins silently, with an error naming the transport rather
than the cause. Raising one buys the next. So the work is DISPATCHED: the call answers with a run
id, and this registry is what the caller polls instead (review-service since 2026-09-10,
rag-service's knowledge import and copy since 2026-10-23, ADR-215).

## What this registry does NOT do, and why that is the right shape

**It does not survive the process.** A run here is an `asyncio.Task` in THIS interpreter: if the
process dies, the run dies with it. A durable store would outlive the run and go on answering
RUNNING about a task that no longer exists — the shape this project already names as reporting
`accepted` under the word `delivered`. The registry's lifetime therefore equals the runs' lifetime
by construction. What a restart costs is the dispatching service's to bound: its work must be
safe to ask for again, and a caller that reads UNKNOWN asks again.

**It does not span replicas.** The map is per-process, so a poll must reach the process that
dispatched. A service that dispatches through this registry must therefore run as ONE replica,
and that is held by `tests/unit/test_contracts/test_a_dispatched_review_can_be_polled_back.py`,
which reads every compose file for every such service — the failure would otherwise be an
intermittent UNKNOWN on a healthy run, indistinguishable from a run that was never dispatched.

**It does not decide what a run means.** It records the answer the work produced, or the cause
that stopped it, and hands both back untouched. What a run carries beyond that — how far it has
got, which line it reviews — is the dispatching service's, on its own subclass of `RunRecord`.

## Why the id comes from the caller

A caller whose read timed out asks again. Were the id minted fresh each time, the repeat would
start a SECOND run of the same work while the first was still going. So the dispatching service
derives the id from the request's own bytes: a repeat while the run is in flight re-attaches to
it, and a repeat after it finished starts a fresh run under the same id — the semantics a caller
asking again actually wants.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from contextvars import Context
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Generic, TypeVar

logger = logging.getLogger(__name__)

#: How long a FINISHED run stays readable. Long enough that a caller polling on any sane interval
#: collects its answer; short enough that a process serving runs for weeks does not accumulate
#: every one it ever ran.
DEFAULT_RETAIN_SECONDS = 3600.0

_Result = TypeVar("_Result")


class RunUndeterminedError(Exception):
    """A run that stopped without anyone proving the work failed.

    Raised BY the run, deliberately, and never inherited by accident: an ordinary exception still
    means FAILED, so a bug cannot quietly become an unknown. `_finish` reads only this marker.

    ## Why the distinction is load-bearing, measured 2026-09-09

    A branch review reported `FAILED` with the reason "reading the change outlived its 1383s
    ceiling ... the measurement was not cancelled and may still be working" — and the Temporal
    execution that dispatch names finished successfully minutes later, once the worker carrying it
    was redeployed. The TEXT was honest and the STATE contradicted it: our own patience expiring is
    not the doer's negative, and this project's rule on delivery verdicts says everything except
    an explicit negative from the doer is unknown.

    Found by the peer session `ai-council-f1`.
    """


class RunState(Enum):
    """Where a record stands, and how much of that is PROVEN.

    "This project has no such run" is deliberately NOT one of them: it is the absence of a record,
    and giving it a value here would let an unfilled record claim it.

    `FAILED` and `UNDETERMINED` are the same shape of stopping and a different claim about the
    work, which is what decides what a person does next — see `RunUndeterminedError`.
    """

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    UNDETERMINED = "undetermined"


@dataclass
class RunRecord(Generic[_Result]):
    """One dispatched run: where it is, and what it produced."""

    run_id: str
    #: Read on every lookup. The id is a digest, not a capability, so a run dispatched under
    #: another project must not be readable through it.
    project_id: str
    state: RunState
    result: _Result | None = None
    failure_reason: str = ""
    #: When the run stopped. `None` while it is going — which is what keeps a long run from ageing
    #: out under itself: retention counts from the FINISH, and a sweep by start time would forget
    #: a run it is still executing.
    finished_at: float | None = None
    #: Held so the task is not garbage-collected mid-run, and so a test can wait for it without
    #: polling.
    task: asyncio.Task[_Result] | None = field(default=None, repr=False)


_Record = TypeVar("_Record", bound=RunRecord[Any])


class RunRegistry(Generic[_Record]):
    """The dispatched runs of this process.

    Not thread-safe and deliberately not locked: everything here runs on one asyncio loop, and a
    lock would suggest a concurrency the services that use it do not have.

    ``noun`` names the run in the reason a person reads when it stops ("the review run did not
    complete: …"), so a failure says WHAT stopped and not merely that something did.
    """

    def __init__(
        self,
        *,
        noun: str,
        retain_seconds: float = DEFAULT_RETAIN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._noun = noun
        self._retain = retain_seconds
        self._clock = clock
        self._runs: dict[str, _Record] = {}

    def start(
        self,
        record: _Record,
        # A COROUTINE factory, not an awaitable one: `asyncio.create_task` takes only a coroutine,
        # so the wider `Awaitable` would have made a legal argument that fails at the one line
        # that matters.
        work: Callable[[], Coroutine[Any, Any, Any]],
        *,
        context: Context | None = None,
    ) -> _Record:
        """Start ``work`` as ``record``, or re-attach to the run already there.

        Re-attaching applies only to a run that is STILL GOING **and dispatched under the same
        project**. A finished record is replaced: a caller asking again for work it has already
        been answered about is asking for the work to be done again.

        The project check is here as well as in `get` because this is also a lookup, and one that
        answered "same id, so same run" without asking would be a second, different answer to who
        owns a run.

        ``context`` is the one the task runs in — a dispatching service that keeps something
        current for the run's own code (the review's `RunProgress`) passes it here.
        """
        self._forget_expired()
        existing = self._runs.get(record.run_id)
        if (
            existing is not None
            and existing.state is RunState.RUNNING
            and existing.project_id == record.project_id
        ):
            return existing
        # The task FIRST, and the record is published only once there is one. `work()` is called
        # here, so a `work` that raises synchronously — and a loop that refuses a new task — would
        # otherwise leave a record RUNNING with no task behind it: `wait` returns at once and `get`
        # answers RUNNING forever, which is exactly the "reports a task that no longer exists"
        # shape this module refuses a durable store for.
        record.task = asyncio.create_task(
            work(), name=f"{self._noun.replace(' ', '-')}-{record.run_id}", context=context,
        )
        record.task.add_done_callback(lambda task: self._finish(record, task))
        self._runs[record.run_id] = record
        return record

    def get(self, run_id: str, *, project_id: str) -> _Record | None:
        """The record, or `None` when this project has no run under that id.

        The project check is part of the lookup rather than a separate step at the caller: a
        second place deciding who may read a run is a second answer to that question, and the two
        would drift.
        """
        self._forget_expired()
        record = self._runs.get(run_id)
        if record is None or record.project_id != project_id:
            return None
        return record

    def running(self, project_id: str) -> list[_Record]:
        """Every run of this project going now."""
        self._forget_expired()
        return [
            record for record in self._runs.values()
            if record.state is RunState.RUNNING and record.project_id == project_id
        ]

    async def wait(self, run_id: str) -> None:
        """Wait for the run under ``run_id`` to stop, if it is still going.

        For tests and for shutdown. Returns immediately for a run that has finished or that this
        registry does not hold; it never raises the run's own failure, because a failure is a
        state to be READ here, not an exception to be caught by whoever happened to wait.
        """
        record = self._runs.get(run_id)
        if record is None or record.task is None:
            return
        await asyncio.wait([record.task])

    def _finish(self, record: _Record, task: asyncio.Task[Any]) -> None:
        """Turn a finished task into the answer a poll will read.

        Never re-raises. This runs as a done-callback on the loop, where an escaping exception
        reaches the loop's exception handler and the record would stay RUNNING forever — a run
        that stopped, reported as one that has not.
        """
        record.finished_at = self._clock()
        if task.cancelled():
            # UNDETERMINED, not FAILED. Cancelling is OUR act — shutdown — and says something
            # about us and nothing about the work, which is exactly the split the two states carry.
            #
            # NAMED BLIND SPOT, measured 2026-09-09 by the peer session `ai-council-f1`: no
            # production caller reaches this branch's RESULT. Cancellation happens when the loop
            # tears tasks down at process exit, and this record is written into a dict that dies
            # moments later; the next poll reaches a different process and reads UNKNOWN. The
            # branch stays because FAILED here would be a proven negative nobody produced.
            record.state = RunState.UNDETERMINED
            record.failure_reason = f"the {self._noun} was cancelled before it finished"
            return
        error = task.exception()
        if error is not None:
            record.state = (
                RunState.UNDETERMINED
                if isinstance(error, RunUndeterminedError)
                else RunState.FAILED
            )
            # The message, not the class: the caller cannot read our logs, so whatever the failing
            # code said has to arrive here or be lost.
            record.failure_reason = self._reason_of(error)
            logger.warning(
                "%s %s failed", self._noun, record.run_id,
                exc_info=(type(error), error, error.__traceback__),
            )
            return
        record.state = RunState.COMPLETED
        record.result = task.result()

    def _reason_of(self, error: BaseException) -> str:
        """What a person reading a failed run is told.

        `str(exc)` alone is empty for several exception types — `TimeoutError()` is the one that
        has actually happened — and an empty `failure_reason` on a FAILED run is indistinguishable
        from a run that failed for no stated reason.
        """
        said = str(error).strip()
        if said:
            return f"the {self._noun} did not complete: {said}"
        return f"the {self._noun} did not complete: {type(error).__name__} with no message"

    def _forget_expired(self) -> None:
        now = self._clock()
        stale = [
            run_id for run_id, record in self._runs.items()
            if record.finished_at is not None and now - record.finished_at > self._retain
        ]
        for run_id in stale:
            del self._runs[run_id]


__all__ = [
    "DEFAULT_RETAIN_SECONDS",
    "RunRecord",
    "RunRegistry",
    "RunState",
    "RunUndeterminedError",
]
