"""Opens each activity's time allowance, so every subprocess wait inside it ends before Temporal does.

**What this does NOT do.** It reads ``start_to_close_timeout`` only: a ``schedule_to_close`` that
would expire sooner, and a ``heartbeat_timeout`` (which caps silence, not lifetime), are not
counted. It starts the clock when THIS worker begins the attempt, not when the server scheduled it,
so time the task spent reaching the worker is not deducted — the reserve absorbs that, it does not
measure it. And it opens an allowance; it caps nothing by itself: a wait that never asks
``work_allowance.bounded_timeout`` is not bounded by it (the gate
``tests/unit/test_orchestrator/test_subprocess_waits_are_bounded_by_the_allowance.py`` finds such
waits in the orchestrator's activities and the shared helpers they use).

**What it does.** A subprocess inside an activity runs under two caps: its own timeout and the
activity's ``start_to_close``. When the activity's fires first, Temporal cancels the activity, the
child is signalled mid-write, and the record says "cancelled" instead of naming the command that
ran out of time. On 2026-09-20 that was a ``git fetch`` allowed 1 800 s inside a 600 s activity:
every heavy pass left a ~300 MB ``tmp_pack_*`` behind, and 171 of them filled the production disk.
With the allowance open, every wait takes the shorter of the two, so our own timeout path runs —
SIGTERM, grace, the cause in the log and in the result — while the activity still has time to
report it.

The clock is LOCAL and monotonic, read when the attempt starts on this worker: ``info.started_time``
comes from the server's clock, and in ``ActivityEnvironment`` it is the epoch.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.work_allowance import allowance
from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor


class _OpenAllowance(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:  # noqa: A002, ANN401 — the SDK's signature
        start_to_close = activity.info().start_to_close_timeout
        with allowance(start_to_close.total_seconds() if start_to_close else None):
            return await self.next.execute_activity(input)


class WorkAllowanceInterceptor(Interceptor):
    """Worker interceptor: every activity attempt runs inside its own ``start_to_close`` allowance."""

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:  # noqa: A002 — the SDK's signature
        return _OpenAllowance(next)
