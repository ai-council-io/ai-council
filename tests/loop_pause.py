"""How long an event loop went without a turn while some work ran — measured, never inferred.

Shared by the tests that hold "this work does not stall its caller": a layer computing in the layer
process (ADR-216), a layer store writing into graph-service. A probe run by hand in a worker's
container calls `worst_pause_while` too, and measures that process as it is.

**What a test's measurement does not count:** a full collection over objects the test process held
before the test began. A test requests `frozen_history`, and inside pytest `worst_pause_while` refuses
to measure without it — see the fixture for why and for what that leaves out.
"""

from __future__ import annotations

import asyncio
import gc
import os
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager

import pytest

#: How often the ticker asks for a turn. A pause shorter than this cannot be told from none.
_TICK_S = 0.01

#: The freeze counts of the histories frozen now — non-empty while a test may measure.
_FROZEN: list[int] = []


@contextmanager
def history_frozen() -> Iterator[int]:
    """Take what the process holds now out of the collector's walks until the block ends.

    Yields how many objects were frozen. Garbage is collected first, so it is freed, not frozen.
    Unfreezing on the way out also releases whatever something else froze in between.
    """
    gc.collect()
    gc.freeze()
    _FROZEN.append(gc.get_freeze_count())
    try:
        yield _FROZEN[-1]
    finally:
        _FROZEN.pop()
        gc.unfreeze()


@pytest.fixture
def frozen_history() -> Iterator[int]:
    """Measure a loop pause over what THIS test builds, not over the test process's past.

    A full collection walks every tracked object, and nothing yields while it runs. A pytest process
    holds every module it collected and whatever the tests before this one left alive; a worker in
    production holds neither. Measured 2026-10-24 on the x10 findings store
    (`test_a_findings_store_at_ten_times_the_largest_source_never_holds_the_loop.py`):

        process                        tracked objects   longest full collection   worst pause
        the test file alone                  111 487            223 ms                0.24 s
        after collecting tests/unit        1 481 864            830 ms                0.86 s
        the same, history frozen         564 left over          183 ms                0.20 s

    Every pytest-xdist worker of the release gate collects the whole suite, so the gate read 0.57 s
    against a 0.5 s bound for a store that had done nothing wrong. Frozen first, a collection walks
    what the test then builds — its input and the work's allocations, which a worker in production
    holds too.

    What it does not see: the collections a production worker pays over ITS start — analysis-worker
    does not freeze its startup heap the way `serve_grpc` services do (ADR-190), and the test
    process's imports are frozen with the rest of its history. Request it before any fixture that
    builds the test's input in this process: what exists when it runs is frozen and no longer counted.
    """
    with history_frozen() as frozen:
        yield frozen


def _refuse_an_unfrozen_test() -> None:
    if "PYTEST_CURRENT_TEST" in os.environ and not _FROZEN:
        msg = (
            "worst_pause_while measured a test outside frozen_history: a full collection would walk "
            "every module the test process collected and every object earlier tests left alive, so "
            "the pause would read the process's past instead of the work. Mark the test "
            '@pytest.mark.usefixtures("frozen_history") (tests/loop_pause.py).'
        )
        raise RuntimeError(msg)


async def worst_pause_while(work: Callable[[], Awaitable[object]]) -> float:
    """The longest stretch the loop went without a turn while *work* ran, in seconds.

    A ticker asks for a turn every 10 ms and records how long each request waited. The stretch that
    ENDS the work is counted too: one more turn is given after the work returns, so a stall in its
    last synchronous step is read before the ticker is cancelled rather than lost with it.
    """
    _refuse_an_unfrozen_test()
    pauses: list[float] = []

    async def tick() -> None:
        previous = time.monotonic()
        while True:
            await asyncio.sleep(_TICK_S)
            now = time.monotonic()
            pauses.append(now - previous)
            previous = now

    ticker = asyncio.create_task(tick())
    await asyncio.sleep(5 * _TICK_S)
    try:
        await work()
        await asyncio.sleep(5 * _TICK_S)
    finally:
        ticker.cancel()
    return max(pauses)
