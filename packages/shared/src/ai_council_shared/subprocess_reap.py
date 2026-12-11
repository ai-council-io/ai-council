"""Stop a spawned child on EVERY exit path, and let it clean up its own children.

Two distinct defects live here, and only one of them is about waiting.

**1. Cancellation left the child running.** ``asyncio.wait_for`` raises
``TimeoutError`` on its own deadline and ``CancelledError`` when the task around
it is cancelled. Every git runner in this repository handled the first and let
the second through, so a cancelled Temporal activity walked away from a live
``git`` — still fetching, still holding its lockfiles — and only the loop's
child watcher, whenever that git eventually finished on its own, collected it.
(asyncio does reap what it spawns: ``ThreadedChildWatcher`` waits in a thread
whether or not anyone awaits. Forgetting our own child is not what makes a
zombie, which is why :func:`reap` can early-return on a set ``returncode``.)

**2. SIGKILL orphaned git's own children.** ``git fetch`` spawns
``git-remote-https`` and ``git index-pack``. SIGKILL cannot be trapped, so
killing git outright leaves those grandchildren running with a dead parent; the
kernel re-parents them to PID 1 **of the container's namespace**, which for our
services is the service's own Python process — and Python never waits for
processes it did not spawn. They stay zombies for the lifetime of the container.
Measured 2026-08-10: **436 zombie ``git`` processes** under one orchestrator,
the whole batch orphaned inside a five-second window.

So SIGTERM first, SIGKILL only after a grace period. git installs a SIGTERM
handler and uses it to reap its own children and unlink its lockfiles — the same
handler whose absence left the orphan ``shallow.lock`` that stopped every
analysis of a project for nineteen days (2026-07-15). Asking politely is not
courtesy here; it is how the subtree gets cleaned up at all.

Belt and braces: containers running these services also need an init as PID 1
(``init: true`` in compose) to reap whatever still gets orphaned — a child killed
by the OOM killer, or a grandchild that outlives its SIGTERMed parent. This
module keeps orphans from being created; the init catches the rest.

The escalation used to be spelled out at one call site and half-spelled at four
others, which is why it lives here now.

Usage — wrap the wait, not the spawn::

    proc = await asyncio.create_subprocess_exec(...)
    async with reaped(proc):
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)

``reaped`` costs nothing on the happy path: a process whose ``communicate()``
returned has already been waited for, and :func:`reap` returns immediately when
it sees a ``returncode``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)

#: Time a child gets to honour SIGTERM before SIGKILL. Long enough for git to
#: unlink its lockfiles; short enough that a child which ignores SIGTERM does
#: not add its own delay to an abort that is already overdue.
SIGTERM_GRACE_SECONDS = 10.0

#: ``communicate()`` rather than ``wait()`` for the final collection: it drains
#: and CLOSES the pipes as well as reading the exit status. Waiting alone leaves
#: the transport open until the garbage collector gets to it, which in a worker
#: that spawns git all day is a slow fd leak on exactly the path already having
#: a bad time.
#:
#: The drain can also FAIL, and :func:`_close_transport` exists for that case.
_DRAIN_TIMEOUT_SECONDS = 5.0

#: Raised by the reaping steps themselves and never worth propagating: the
#: process died between two calls (``ProcessLookupError``), the grace window
#: closed (``TimeoutError``), or the task got cancelled again mid-reap
#: (``CancelledError``). Swallowing the re-delivered cancellation here does not
#: lose it — :func:`reaped` runs inside a ``finally`` and the original
#: ``CancelledError`` still propagates once the block ends.
_REAP_NOISE = (TimeoutError, ProcessLookupError, asyncio.CancelledError)


def transport_of(
    proc: asyncio.subprocess.Process,
) -> asyncio.SubprocessTransport | None:
    """The transport behind *proc*, or ``None`` if this runtime keeps none.

    Public so that a test can look at the same object :func:`_close_transport`
    acts on, instead of restating the private attribute name and drifting from
    it. There is no supported equivalent: ``Process`` exposes ``stdin`` as a
    writer and ``stdout``/``stderr`` as readers, and a reader cannot be closed.
    Reaching for a private attribute is the same bargain the rest of this
    file's precision makes — made once, here, rather than at each caller.
    """
    return getattr(proc, "_transport", None)


def _close_transport(proc: asyncio.subprocess.Process) -> None:
    """Leave the subprocess transport with nothing for its finaliser to do.

    What this does NOT do: it does not wait for anything and it does not read
    anything. Whatever the pipes still held is discarded — by the time this
    runs the process is dead and the drain has already been given its window.

    asyncio closes this transport by itself, but only on the happy path:
    ``SubprocessStreamProtocol._maybe_close_transport`` fires once EVERY pipe
    has reached EOF *and* the process has exited. A child that leaves a
    grandchild holding the inherited write ends never satisfies the first half
    — SIGKILL reaches the child, not its children — so ``communicate()`` times
    out here and the transport stays open with live pipes in it.

    That object then does real work in ``__del__``: it closes each pipe, and a
    pipe transport's ``close()`` schedules a callback on its loop. Whenever the
    collector reaches it after the loop is gone, that raises ``RuntimeError:
    Event loop is closed`` — and a finaliser has no caller, so Python routes it
    to ``sys.unraisablehook``, where it surfaces on whatever happens to be
    running. Measured 2026-09-08: two of these, born in one orchestrator test
    that drives a SIGTERM-ignoring child, reported against an unrelated
    workflow test in the same directory.

    Unconditional rather than only-on-failure. It costs three ``close()`` calls
    that are no-ops when asyncio already did it, and an exception for the happy
    path is exactly the kind of thing that stops being true when a caller uses
    ``wait()`` instead of ``communicate()``.

    """
    transport = transport_of(proc)
    if transport is None:  # pragma: no cover — not reachable on CPython today
        return
    # A closed loop is the very state this exists to keep the finaliser out of;
    # if we are somehow already in it, there is nothing left to salvage.
    with contextlib.suppress(RuntimeError):
        transport.close()


async def reap(
    proc: asyncio.subprocess.Process, *, grace: float = SIGTERM_GRACE_SECONDS,
) -> None:
    """Leave *proc* dead, waited for, and its transport closed.

    "A no-op once it has been reaped" is true of the SIGNALLING only: an
    already-collected child still goes through :func:`_close_transport`,
    because a caller that waited with ``wait()`` rather than ``communicate()``
    leaves the pipes open and asyncio never closes the transport for it.

    Never raises. This runs on failure and cancellation paths, where a second
    exception would displace the one being handled.
    """
    if proc.returncode is not None:
        _close_transport(proc)
        return

    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    with contextlib.suppress(*_REAP_NOISE):
        await asyncio.wait_for(proc.wait(), timeout=grace)

    if proc.returncode is None:
        logger.warning("pid %s ignored SIGTERM for %.0fs; killing", proc.pid, grace)
        with contextlib.suppress(ProcessLookupError):
            proc.kill()

    with contextlib.suppress(*_REAP_NOISE, ValueError):
        await asyncio.wait_for(proc.communicate(), timeout=_DRAIN_TIMEOUT_SECONDS)

    if proc.returncode is None:
        # Nothing left to try in-process. The event loop's child watcher may
        # still collect it; say so rather than let it vanish silently.
        logger.error("pid %s could not be reaped", proc.pid)

    _close_transport(proc)


@contextlib.asynccontextmanager
async def reaped(
    *procs: asyncio.subprocess.Process, grace: float = SIGTERM_GRACE_SECONDS,
) -> AsyncIterator[None]:
    """Reap every process in *procs* however the block ends.

    Return, ``raise``, or cancellation — all three land in the ``finally``.
    Processes are reaped in the order given, which for a pipeline means naming
    the **consumer first**: killing the reader makes the writer's next write
    fail, whereas killing the writer first can leave the reader blocked on a
    pipe that will not close until the writer is collected.
    """
    try:
        yield
    finally:
        for proc in procs:
            await reap(proc, grace=grace)
