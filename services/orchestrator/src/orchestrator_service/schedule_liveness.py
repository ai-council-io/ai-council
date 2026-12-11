"""Watches whether Temporal schedules are still firing, from outside Temporal's scheduler.

## What this does NOT do

It does not restart a schedule, does not say WHY one is late, and does not distinguish a
schedule that never armed from one that armed and lost its timer. It publishes one number per
schedule — how many seconds late its next action is — and leaves every decision to a reader.

It is also blind to a schedule that fires but whose WORK fails: a schedule can be perfectly
punctual while every run it starts ends in an error. That is a different question, answered by
each workflow's own metrics.

**It cannot see a schedule that is GONE.** Measured 2026-09-10 while building the positive
control for this module: terminating a scheduler workflow removes its schedule from
`list_schedules` entirely, so the label is swept and nothing alarms. That is right for a
deliberate `schedule delete` and wrong for any other way a schedule could vanish — the cover
here is "listed but late", never "no longer listed". The orchestrator recreates every schedule
from code on startup, so the exposure is the window between a disappearance and the next
restart; closing it properly needs a second comparison (declared-in-code against listed) that
is not built.

**The end-to-end proof is missing, and this is what stands in its place.** The fault this was
written for cannot be reproduced on demand: it needs a schedule whose scheduler workflow is
alive with a pending timer that will never fire, which is a Temporal shard-level accident. The
attempt to stage it by terminating a throwaway schedule's workflow produced a DIFFERENT state
(the schedule vanished from the listing), and is recorded above as its own blind spot rather
than counted as a pass. What IS measured, and the chain it supports:

    `list_schedules` sends no signal          3 calls, 0 new signals, untouched control at 0
    therefore it cannot recompute             a recomputation is what the signal triggers
    therefore it reads a STORED record        the one the scheduler workflow writes when it acts
    a frozen scheduler never writes again     it is frozen
    so the stored time recedes into the past  which is what this gauge measures

The last step is inference, not observation. During the outage `NextRunTime` did read "1 day
ago" through `describe`, which is the same field — but `describe` refreshes, so that reading
is not evidence about what the LISTING would have shown.

## Why it exists

Measured 2026-09-10. `rollup-knowledge-access`, `close-stale-sessions` and
`analysis-job-reconciliation` had not fired since 2026-08-22 08:00 UTC — nineteen days. One
lost row in Temporal's `timer_tasks` is enough: a timer task is created only for the EARLIEST
pending timer of a workflow, so once that one is gone every later timer gets no task and the
schedule can never re-arm. The state lives in Postgres, so rebuilding the Temporal container
did not clear it, and the three workflows accumulated 24-27 pending timers each against
exactly 1 on every healthy neighbour.

Nothing anywhere said so. The aggregate the rollup feeds is the only place knowledge-access
history survives monthly partition retention, so the silence was a countdown to unrecoverable
loss rather than a delay.

## Two design decisions that are decisions, not taste

**Not a Temporal schedule.** This runs as a plain asyncio task on the orchestrator's own loop.
A watchdog scheduled by the mechanism it watches stops when that mechanism stops, and reports
nothing at exactly the moment it is needed.

**`list_schedules`, never `describe`.** `temporal schedule describe` sends the scheduler
workflow a `refresh` signal, which wakes it and makes it act. A watchdog built on `describe`
would therefore REPAIR the fault it is measuring and could only ever report health — measured
with a control: the polled schedule gained a signal, the untouched neighbour did not. `list`
was measured the same way and is clean: three calls, zero new signals on either schedule.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from orchestrator_service.metrics import temporal_schedule_overdue_seconds

if TYPE_CHECKING:
    from temporalio.client import Client

logger = logging.getLogger(__name__)

#: One minute. Fast enough that a stopped schedule is visible well inside any alert's window,
#: cheap enough to be uninteresting: the call is a visibility-store read, not a workflow poll.
SCHEDULE_LIVENESS_INTERVAL_S = 60

#: Labels this process has published, so one that disappears can be REMOVED rather than left
#: at its last value. A labelled gauge holds a label for the life of the process, so a deleted
#: schedule would otherwise report its final lateness for ever — and, being overdue, alarm for
#: ever. Nothing else in this module carries state.
_published: set[str] = set()


async def publish_schedule_liveness(client: Client, *, now: datetime | None = None) -> None:
    """One pass: read every schedule's next action time and publish how late it is.

    Errors are swallowed with their cause logged — a watchdog that dies of its own exception
    is the failure it exists to report, one layer up.
    """
    moment = now or datetime.now(UTC)
    seen: set[str] = set()
    try:
        async for listed in await client.list_schedules():
            schedule_id = str(getattr(listed, "id", "") or "")
            if not schedule_id:
                continue
            due = _earliest_action(listed)
            if due is None:
                # Paused, or a spec with nothing left to run. NOT zero: that is the healthiest
                # value this gauge can print, and it would be printed for a schedule nobody
                # can say anything about.
                continue
            seen.add(schedule_id)
            temporal_schedule_overdue_seconds.labels(schedule_id=schedule_id).set(
                max(0.0, (moment - due).total_seconds()),
            )
    except Exception:  # noqa: BLE001 — a broken watchdog must not take the worker with it
        logger.warning("Could not read Temporal schedules for liveness", exc_info=True)
        return

    for gone in _published - seen:
        with contextlib.suppress(KeyError):
            temporal_schedule_overdue_seconds.remove(gone)
    _published.clear()
    _published.update(seen)


def _earliest_action(listed: object) -> datetime | None:
    """The soonest pending action, or None when the listing carries none.

    The EARLIEST is the one that decides: a schedule listing several upcoming times is late
    the moment the first of them passes, and taking any later one would hide exactly the
    window this mechanism exists to see.
    """
    info = getattr(listed, "info", None)
    times = list(getattr(info, "next_action_times", None) or []) if info else []
    return min(times) if times else None


async def watch_schedule_liveness(client: Client) -> None:
    """Publish liveness for ever, on the orchestrator's own loop."""
    while True:
        await publish_schedule_liveness(client)
        await asyncio.sleep(SCHEDULE_LIVENESS_INTERVAL_S)
