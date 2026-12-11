"""Call something at most once per interval, however fast the loop around it runs (ADR-169).

Made for heartbeats. Temporal's SDK keeps an activity's heartbeat details in a local queue of
1 000 entries (temporalio 1.31.0) and drains it from a task that runs only when the activity
yields to the event loop. A loop over messages that are already buffered — a parser streaming
small files faster than they are read — never yields, so one beat per item raised
``asyncio.QueueFull`` on the thousand-and-first and failed the analysis of the review load world
in one second. Paced, the same loop beats once a second, far inside any heartbeat timeout.

**What it does NOT do.** It never calls on the caller's behalf: an interval with no call is an
interval with no beat, so a loop that stops iterating stops beating — which is what a heartbeat
is for. And it keeps no backlog: calls inside the interval are dropped, not queued, so pass it
details that describe the state NOW (a running count), never a list of events.
"""

from __future__ import annotations

import time
from collections.abc import Callable


class Paced:
    """``call`` at most once per ``every`` seconds; the first call always goes through."""

    def __init__(
        self,
        call: Callable[..., object],
        *,
        every: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._call = call
        self._every = every
        self._clock = clock
        self._last: float | None = None

    def __call__(self, *args: object) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < self._every:
            return
        self._last = now
        self._call(*args)


__all__ = ["Paced"]
