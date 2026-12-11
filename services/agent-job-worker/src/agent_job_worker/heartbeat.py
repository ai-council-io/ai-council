"""Every host job tells the Temporal server it is alive, and stops — in one line — once the server
no longer holds it.

**What this does NOT do.** It does not make the server notice a DEAD worker sooner: that needs a
``heartbeat_timeout`` on the dispatch, which the orchestrator does not set — a worker older than
this module does not heartbeat and would then be failed by it. It does not stop a job between two
heartbeats: the server's answer comes back with the next one the SDK sends (at most every
:data:`BEAT_EVERY_S`, the throttle :func:`agent_job_worker.main.build_worker` gives the worker), so
a model call that ends inside that window still ends, and its answer is refused by the server
("Activity not found on completion", one line from sdk-core). And it knows only the reasons the
SDK hands it: a server that drops an attempt without answering a heartbeat for it is not seen.

**Why.** A host job waits minutes on ``claude``, and until 2026-10-23 none of them heartbeated, so
nothing could carry the server's word back to it. On the night of 2026-10-22 the host slept for
ten hours with four knowledge-review runs in flight: on waking the server — counting
``start_to_close`` on the wall clock — timed them all out, their workflows removed the checkouts,
and the worker — whose own timer counts the monotonic clock, which a suspend does not move — let
every ``claude`` finish, asked a correction in a checkout that was gone, logged a traceback and
spent six model calls whose answers nobody could take. (``knowledge/note/a684e6edb16449bc87dca952329b83fb``.)

**What it does.** Each attempt runs beside a task that heartbeats on a timer. When the server
answers that it holds no such attempt, sdk-core cancels the activity; ``reaped`` in the runner turns
that into a SIGTERM for the CLI, and the cancellation reaches this interceptor. temporalio files
such a cancellation — not one asked for, so not "cancelled" — as "Completing activity as failed"
WITH a traceback; here it leaves as one WARNING naming the cause and a BENIGN failure the SDK logs at
DEBUG. A cancellation that WAS asked for (the workflow's, the worker's own stop) passes through
unchanged: the SDK already reports those as cancellations, and the orchestrator reads the worker's
stop as "did not run" (``out_of_band.is_worker_shutdown``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

from temporalio import activity
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

logger = logging.getLogger(__name__)

#: How often a host job says it is alive — and so, at worst, how long a job the server has given up
#: on keeps running before it hears so. Cheap: one call to Temporal per running job.
BEAT_EVERY_S: Final = 10.0

#: The failure a job the server no longer holds ends with. Nobody reads it — the server has dropped
#: the attempt — so it exists to keep the SDK from logging a traceback, and to name the case in a
#: debug log.
GONE_ERROR_TYPE: Final = "HostJobGone"


def server_gave_up(details: activity.ActivityCancellationDetails | None) -> str:
    """Why the server no longer holds this attempt, in words — "" when the cancellation is one that
    was asked for (or there is none), which the SDK reports correctly on its own."""
    if details is None:
        return ""
    if details.not_found:
        return "the server no longer knows it: it timed out there, or its workflow ended"
    if details.timed_out:
        return "its start_to_close ran out"
    return ""


async def _beat(every: float) -> None:
    while True:
        activity.heartbeat()
        await asyncio.sleep(every)


class _Beating(ActivityInboundInterceptor):
    def __init__(self, next: ActivityInboundInterceptor, every: float) -> None:  # noqa: A002 — the SDK's name
        super().__init__(next)
        self._every = every

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:  # noqa: A002, ANN401 — the SDK's signature
        beat = asyncio.create_task(_beat(self._every), name="host-job-heartbeat")
        try:
            return await self.next.execute_activity(input)
        except asyncio.CancelledError:
            why = server_gave_up(activity.cancellation_details())
            if not why:
                raise
            name = activity.info().activity_type
            logger.warning(
                "%s: the Temporal server no longer holds this attempt — %s; its CLI was stopped and "
                "nothing more is asked of the model", name, why,
            )
            raise ApplicationError(
                f"{name} stopped: {why}", type=GONE_ERROR_TYPE, non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from None
        finally:
            beat.cancel()


class HeartbeatInterceptor(Interceptor):
    """Worker interceptor: every host activity attempt heartbeats, and ends in one line when the
    server has given it up. ``every`` is :data:`BEAT_EVERY_S` but for a test that cannot wait it."""

    def __init__(self, every: float = BEAT_EVERY_S) -> None:
        self._every = every

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:  # noqa: A002 — the SDK's signature
        return _Beating(next, self._every)
