"""Reaping, against REAL child processes.

A mock would prove nothing here: every claim is about what the OS does with a
child — whether it is still running, whether its exit status has been collected,
whether SIGTERM was enough. The children are ``sleep`` and small ``python -c``
programs and cost milliseconds.

Two defects are guarded here. Cancellation used to leave the child RUNNING:
``wait_for`` raises ``TimeoutError`` on its own deadline and ``CancelledError``
when the surrounding task is cancelled, and every git runner handled only the
first. And SIGKILL used to orphan git's own children, which re-parent to PID 1 of
the container namespace — our service process, which never waits for what it did
not spawn — where they stay zombies: 436 of them under one orchestrator
(2026-08-10). Hence :func:`test_sigterm_is_tried_before_sigkill`.
"""
from __future__ import annotations

import asyncio
import gc
import os
import signal
import sys

import pytest
from ai_council_shared import subprocess_reap as reap_module
from ai_council_shared.subprocess_reap import reap, reaped, transport_of

#: Ignores SIGTERM and keeps running, so the SIGKILL escalation is observable.
_STUBBORN = (
    "import signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "time.sleep(60)\n"
)


async def _sleeper(seconds: float = 60.0) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        "sleep", str(seconds),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


def _is_alive(pid: int) -> bool:
    """Whether *pid* is a live process — a zombie does NOT count as alive.

    ``os.kill(pid, 0)`` succeeds for a zombie too: it still has a PID until the
    parent waits for it. Reading the state out of ``/proc`` is what distinguishes
    "running" from "exited but uncollected", which is the whole subject here.
    """
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            state = fh.read().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return False
    return state != "Z"


@pytest.mark.asyncio
async def test_cancellation_reaps_the_child() -> None:
    """The path that leaked: cancel the waiter, and the child must not survive."""
    started: asyncio.Future[asyncio.subprocess.Process] = asyncio.Future()

    async def run() -> None:
        proc = await _sleeper()
        started.set_result(proc)
        async with reaped(proc):
            await asyncio.wait_for(proc.communicate(), timeout=60)

    task = asyncio.create_task(run())
    proc = await started
    await asyncio.sleep(0.05)
    assert _is_alive(proc.pid)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert proc.returncode is not None, "child was never waited for — zombie"
    assert not _is_alive(proc.pid)


@pytest.mark.asyncio
async def test_timeout_reaps_the_child() -> None:
    """The path that was already handled stays handled."""
    proc = await _sleeper()
    async with reaped(proc):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(proc.communicate(), timeout=0.05)

    assert proc.returncode is not None
    assert not _is_alive(proc.pid)


@pytest.mark.asyncio
async def test_exception_in_the_block_reaps_the_child() -> None:
    """Any exception, not only the two anticipated ones."""
    proc = await _sleeper()
    with pytest.raises(RuntimeError):
        async with reaped(proc):
            raise RuntimeError("boom")

    assert proc.returncode is not None
    assert not _is_alive(proc.pid)


@pytest.mark.asyncio
async def test_sigterm_is_tried_before_sigkill() -> None:
    """git cleans its lockfiles from a SIGTERM handler, so it must get one.

    Killing outright is what left the orphan ``shallow.lock`` that stopped every
    analysis of a project for nineteen days (2026-07-15).
    """
    proc = await asyncio.create_subprocess_exec(
        "python3", "-c",
        "import signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: (print('term'), sys.exit(7)))\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None
    await asyncio.wait_for(proc.stdout.readline(), timeout=10)

    await reap(proc)

    assert proc.returncode == 7, "exited via its SIGTERM handler, not SIGKILL"
    assert not _is_alive(proc.pid)


@pytest.mark.asyncio
async def test_sigkill_follows_when_sigterm_is_ignored() -> None:
    """A child that traps SIGTERM must not hold the grace window open forever."""
    proc = await asyncio.create_subprocess_exec(
        "python3", "-c", _STUBBORN,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.sleep(0.2)

    await reap(proc, grace=0.3)

    assert proc.returncode == -signal.SIGKILL
    assert not _is_alive(proc.pid)


@pytest.mark.asyncio
async def test_reap_is_a_noop_on_an_already_collected_child() -> None:
    """The happy path pays nothing: ``communicate()`` already reaped it."""
    proc = await asyncio.create_subprocess_exec(
        "true", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()
    assert proc.returncode == 0

    await reap(proc)

    assert proc.returncode == 0


@pytest.mark.asyncio
async def test_asyncio_collects_a_child_nobody_awaited() -> None:
    """Why :func:`reap` may early-return, and why forgetting a child is not the bug.

    ``ThreadedChildWatcher`` waits for every process the loop spawned, in a
    thread, whether or not anyone awaits it. So our own children do not rot into
    zombies by being dropped — the 436 measured in production were git's own
    children, orphaned by SIGKILL and re-parented to the container's PID 1.

    Pinned as a test because the first fix for that incident was written on the
    opposite assumption.
    """
    proc = await asyncio.create_subprocess_exec(
        "true", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.sleep(0.3)

    assert proc.returncode == 0, "the watcher collects it with nobody awaiting"
    assert not _is_alive(proc.pid)


@pytest.mark.asyncio
async def test_both_ends_of_a_pipeline_are_reaped() -> None:
    """Two processes joined by a pipe: neither may be left behind."""
    read_fd, write_fd = os.pipe()
    producer = await asyncio.create_subprocess_exec(
        "sleep", "60", stdout=write_fd, stderr=asyncio.subprocess.DEVNULL,
    )
    os.close(write_fd)
    consumer = await asyncio.create_subprocess_exec(
        "cat", stdin=read_fd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    os.close(read_fd)

    async with reaped(consumer, producer):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(consumer.communicate(), timeout=0.05)

    assert producer.returncode is not None
    assert consumer.returncode is not None
    assert not _is_alive(producer.pid)
    assert not _is_alive(consumer.pid)


# ---------------------------------------------------------------------------
# The transport, not just the process
# ---------------------------------------------------------------------------

#: Ignores SIGTERM *and* leaves a grandchild holding the inherited pipe write
#: ends, so killing the parent produces no EOF on stdout/stderr and the final
#: ``communicate()`` in :func:`reap` cannot finish.
#:
#: ``print('ready')`` before the sleep is not decoration: :func:`reap` signals
#: immediately, and a child SIGTERMed during interpreter startup dies at -15
#: with neither the handler installed nor the grandchild spawned — a test that
#: skips the handshake silently measures the ordinary drainable path instead.
#: Measured while writing this: without it, ``returncode`` came back -15 and the
#: transport closed cleanly, so the assertion below passed against the broken
#: code.
_LEAVES_A_GRANDCHILD_ON_THE_PIPES = (
    "import signal, subprocess, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'])\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)


async def _undrainable() -> asyncio.subprocess.Process:
    """A live child whose pipes will never reach EOF. Ready when it returns."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _LEAVES_A_GRANDCHILD_ON_THE_PIPES,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None
    await asyncio.wait_for(proc.stdout.readline(), timeout=10)
    return proc


@pytest.mark.asyncio
async def test_a_child_whose_pipes_cannot_be_drained_still_closes_its_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The discriminating input: a child that CANNOT be drained.

    On a child that exits normally every version looks the same — asyncio closes
    the subprocess transport itself once every pipe has reached EOF *and* the
    process has exited (``SubprocessStreamProtocol._maybe_close_transport``).
    Here the grandchild holds the write ends open, so that condition is never
    met, the drain times out, and the transport is left open with live pipes in
    it. Its finaliser then does real work whenever the collector reaches it; if
    that is after the loop is gone, ``__del__`` raises ``RuntimeError: Event
    loop is closed`` into ``sys.unraisablehook`` and lands on whichever test is
    running at the time.

    The first two assertions are controls: both hold before and after the fix,
    so a red run here says the transport was left open rather than that reaping
    or the fixture broke.
    """
    monkeypatch.setattr(reap_module, "_DRAIN_TIMEOUT_SECONDS", 0.3)
    proc = await _undrainable()

    await reap(proc, grace=0.2)

    assert proc.returncode == -signal.SIGKILL, "control: SIGTERM really was ignored"
    assert not _is_alive(proc.pid), "control: the child itself was reaped"
    transport = transport_of(proc)
    assert transport is not None, "control: this runtime keeps a transport at all"
    assert transport.is_closing(), (
        "the drain gave up and nobody closed the transport, so its finaliser "
        "still has pipes to close"
    )


def test_a_reaped_child_raises_nothing_after_its_loop_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The symptom as it actually appeared, end to end.

    Not a mock of the finaliser: a real loop is created, a real undrainable
    child is reaped in it, the loop is closed, and the transport is then
    collected with no loop to call into. Before the fix this raised
    ``RuntimeError: Event loop is closed`` inside
    ``BaseSubprocessTransport.__del__``; because a finaliser has no caller,
    Python routes that to ``sys.unraisablehook``, which is why it surfaced on an
    unrelated test in another directory rather than here.

    Deliberately synchronous: the point is what happens AFTER the loop closes,
    which a coroutine test cannot reach.
    """
    monkeypatch.setattr(reap_module, "_DRAIN_TIMEOUT_SECONDS", 0.3)
    unraisable: list[object] = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)

    async def spawn_and_reap() -> None:
        proc = await _undrainable()
        await reap(proc, grace=0.2)

    asyncio.run(spawn_and_reap())
    gc.collect()

    assert not unraisable, [
        f"{item.exc_type.__name__}: {item.exc_value}"  # type: ignore[attr-defined]
        for item in unraisable
    ]
