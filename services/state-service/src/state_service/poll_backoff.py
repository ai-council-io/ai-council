"""How long a repository waits before its commit poll is attempted again.

A repository that the forge refuses — deleted, renamed, or access revoked — used to be
asked at the sweep's own cadence forever. Measured on production 2026-09-14: 288 refusals
a day for one repository, and nothing anywhere said why it had gone quiet.

The swallow stays deliberate (one dead repository must not pause the sweep for every other
project, see ``knowledge/decision/e9410f167a6b400c9a5e48522c1e8c03``); what is added is
that the swallow now teaches the next sweep something.

## Why this lives here rather than in the caller

The delay is written into ``repositories.poll_next_at`` and read back by the SQL that
selects pollable rows, so the state service is the one place that can guarantee a single
implementation. A copy in the orchestrator would be a second policy nobody could see
diverging — and the orchestrator is not the only future caller: the same shape fits the
ticket-source sweep and ``_merges_from_forge``, which hit the same 404s.

## What it does NOT do

It does not distinguish WHY the forge refused. A 404 (the repository is gone) and a 502
(the forge is having a bad minute) back off identically, which is deliberate for now: the
delay is bounded by a day either way, and classifying refusals correctly needs the
provider's own vocabulary at a layer that does not have it. The cost is that a forge
outage of a few minutes can leave a healthy repository waiting up to its current delay.
"""

from __future__ import annotations

from datetime import timedelta

#: First wait after a single failure. Longer than the five-minute sweep interval, so one
#: failure actually skips a sweep rather than being rounded away by it.
POLL_BACKOFF_BASE = timedelta(minutes=10)

#: Each further consecutive failure multiplies the wait by this.
POLL_BACKOFF_FACTOR = 2

#: The ceiling. A repository restored on the forge must not stay invisible for longer than
#: a day after somebody fixes it, and an operator who repaired access at 09:00 should see
#: the poll resume the same working day.
POLL_BACKOFF_CAP = timedelta(hours=24)


def _steps_to_cap() -> int:
    """How many doublings the base needs to reach the ceiling.

    Derived rather than written down, so changing the base, the factor or the cap cannot
    leave a stale constant behind. It also has to exist: `FACTOR ** failures` with the
    count straight off a column raises `OverflowError` long before `min()` is reached —
    a thousand consecutive failures is not a hypothetical for a repository that was
    deleted two years ago, and the crash would land in the poll path, not here.
    """
    steps, delay = 0, POLL_BACKOFF_BASE
    while delay < POLL_BACKOFF_CAP:
        steps, delay = steps + 1, delay * POLL_BACKOFF_FACTOR
    return steps


_STEPS_TO_CAP = _steps_to_cap()


def next_poll_delay(consecutive_failures: int) -> timedelta:
    """How long to wait before polling again, given the failures seen back to back.

    ``0`` (and anything below it) means due now: that is what a SUCCESSFUL poll writes,
    and it has to mean "ask again next sweep" rather than "wait the base delay", or a
    repository answering every time would drift into a ten-minute cadence for no reason.
    """
    if consecutive_failures <= 0:
        return timedelta(0)
    steps = min(consecutive_failures - 1, _STEPS_TO_CAP)
    return min(POLL_BACKOFF_BASE * (POLL_BACKOFF_FACTOR**steps), POLL_BACKOFF_CAP)
