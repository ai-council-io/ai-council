"""The directory's wall-clock ceiling, checked rather than assumed.

`conftest.py` arms a ceiling on every test here so that a workflow task which cannot
activate reports instead of running forever (the reasoning is in that module's docstring).
An autouse fixture that quietly stopped arming would leave the whole directory unprotected
and nothing would say so — the suite would simply pass, as it did before the fixture
existed. These three tests are what makes its absence loud.

They live in a test module rather than beside the fixture on purpose: pytest does not
collect `conftest.py`, so self-tests written there run only when somebody names the file,
which is never.
"""

from __future__ import annotations

import asyncio
import signal

import pytest

from .conftest import WALL_CLOCK_CEILING_S, WallClockCeilingError, _fire


def test_the_ceiling_is_armed() -> None:
    """The fixture is autouse, so its absence would be silent — this is what says so."""
    assert signal.getsignal(signal.SIGALRM) is _fire
    remaining, _ = signal.getitimer(signal.ITIMER_REAL)
    assert 0 < remaining <= WALL_CLOCK_CEILING_S


@pytest.mark.wall_clock_ceiling(0.5)
def test_the_ceiling_interrupts_a_blocked_event_loop() -> None:
    """The control: it stops the real shape of the hang, not a busy loop.

    What has to be interrupted is an IDLE event loop waiting on a future nobody will set —
    which is what a workflow task that cannot activate leaves behind. Nothing inside
    asyncio can time that out from the inside, which is why the ceiling is a signal.
    """

    async def never_resumes() -> None:
        await asyncio.Event().wait()

    with pytest.raises(WallClockCeilingError):
        asyncio.run(never_resumes())


@pytest.mark.wall_clock_ceiling(3600)
def test_the_marker_raises_the_ceiling() -> None:
    """Without this the escape hatch could be broken and nobody would find out."""
    remaining, _ = signal.getitimer(signal.ITIMER_REAL)
    assert remaining > WALL_CLOCK_CEILING_S
