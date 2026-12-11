"""How much of the enclosing unit of work's time is left — read at every subprocess wait.

**What this does NOT do.** It caps only a wait that ASKS: a site that calls ``asyncio.wait_for``
with its own number and never calls :func:`bounded_timeout` is not capped by anything here (for
orchestrator activities that is enforced by
``tests/unit/test_orchestrator/test_subprocess_waits_are_bounded_by_the_allowance.py``). It knows
only an allowance somebody OPENED: the orchestrator's worker interceptor opens one per activity;
no other worker does, so there every wait keeps the number it asked for. It counts from the moment
the allowance was opened on THIS process, not from the server's attempt start, so the time a task
spent in transit to the worker is not deducted — the reserve absorbs that, it does not measure it.
And it knows nothing about a heartbeat timeout, which caps silence rather than lifetime.

**What it does.** Every layer in a path is a cap, and the shortest one wins with an error that
names that layer instead of the cause. For a subprocess inside a Temporal activity the activity's
``start_to_close`` is the outer cap. When it fires first, Temporal cancels the activity, the child
is signalled mid-write, and the record says "cancelled" where it should name the command that ran
out of time. So the inner cap — the wait on the child — has to be the SHORTER one, with room left
to signal the child, wait out its grace, and report. That is the reverse of a gRPC call, whose
transport deadline is set LONGER than the server's budget so that the server's own error arrives
(``grpc_client.deadline_for_budget``).

Measured 2026-09-20 in production: ``refresh_branch_refs`` ran under a 600 s ``start_to_close``
and waited on a ``git fetch`` allowed 1 800 s. On every pass heavy enough to need more than ten
minutes Temporal fired first, the fetch was signalled mid-download, and each attempt left a
~300 MB ``tmp_pack_*`` in the clone. 171 of them filled the host's disk and stopped every database
on it.

The allowance lives in a context variable so that one place can open it — at the entry of the
unit of work — and every wait below reads it without being passed anything: helpers in this
package are called from many services and from activities alike, and a parameter threaded through
all of them is a registry of call sites that the next helper forgets. A context variable is copied
into every task created inside the ``with``, which is what fan-out needs.
"""
from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

#: The share of an allowance kept back from every wait, for the steps that come AFTER a child is
#: stopped: SIGTERM, the grace a well-behaved child gets to remove its lockfiles, the pipe drain,
#: and the activity writing down what happened. A fraction, because a fixed number would zero
#: every wait in a short activity.
RESERVE_FRACTION = 0.2

#: ...and no more than this, because past it the reserve is time the work could have used.
#: Sized from what it must cover: ``subprocess_reap``'s grace (10 s) plus its drain, plus a report.
RESERVE_CAP_S = 30.0

#: Monotonic instant by which every wait in this context must have ended. ``None`` = nobody
#: opened an allowance, and waits keep the number they ask for.
_DEADLINE: ContextVar[float | None] = ContextVar("ai_council_work_allowance", default=None)

#: The clock. A module attribute so a test can move time by hand instead of sleeping.
_now = time.monotonic


def _reserve(total_s: float) -> float:
    return min(RESERVE_CAP_S, total_s * RESERVE_FRACTION)


@contextmanager
def allowance(total_s: float | None) -> Iterator[None]:
    """Run the body under an allowance of ``total_s`` seconds from now.

    ``None`` or a non-positive value opens nothing — an activity dispatched without a
    ``start_to_close`` has no cap of Temporal's to beat. Nested allowances take the EARLIER
    deadline: an inner one may tighten the outer, never extend it.
    """
    if total_s is None or total_s <= 0:
        yield
        return
    deadline = _now() + total_s - _reserve(total_s)
    outer = _DEADLINE.get()
    token = _DEADLINE.set(deadline if outer is None else min(outer, deadline))
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def remaining() -> float | None:
    """Seconds left before every wait here must have ended; ``None`` outside any allowance."""
    deadline = _DEADLINE.get()
    if deadline is None:
        return None
    return max(0.0, deadline - _now())


def bounded_timeout(requested: float) -> float:
    """``requested``, or what is left of the enclosing allowance, whichever is SHORTER.

    Only ever shortens. Returns ``0.0`` rather than a negative once the allowance is spent:
    ``asyncio.wait_for`` then ends the wait at once and the site's own timeout path runs, which
    is where the child is reaped and the cause is written down.
    """
    left = remaining()
    return requested if left is None else min(requested, left)
