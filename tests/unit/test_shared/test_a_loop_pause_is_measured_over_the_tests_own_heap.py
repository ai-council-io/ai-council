"""A loop-pause test measures over what it builds, not over the test process's past (`tests/loop_pause.py`).

2026-10-24: the x10 findings store paused 0.24 s alone and 0.86 s in a process that had collected
`tests/unit`, as every xdist worker of the release gate does — its longest full collection walked
1.48 million objects the store never made. `frozen_history` takes them out of the collector's walks,
and inside pytest `worst_pause_while` refuses a test that did not ask for it.

2026-10-25: the refusal reached only the tests that call `worst_pause_while`. The x10 layer-process
test timed the loop with a ticker of its own, was not marked, and failed the release gate at 1.47 s
(0.76 s reproduced: alone it passes, after collecting `tests/unit` it does not). So no test keeps a
ticker of its own: `test_no_test_times_the_loop_with_a_ticker_of_its_own` below.
"""

from __future__ import annotations

import ast
import asyncio
import gc
import textwrap

import pytest

from tests.loop_pause import history_frozen, worst_pause_while
from tests.unit.repo_files import REPO_ROOT, repo_files

#: The one module allowed to time the loop's turns itself: every other test measures through it.
_LOOP_PAUSE = REPO_ROOT / "tests" / "loop_pause.py"


def tickers_in(source: str) -> list[int]:
    """Lines of the loops in *source* that time the event loop's turns themselves.

    The shape of `worst_pause_while`'s own ticker: a `while` that sleeps, reads `time.monotonic()` or
    `time.perf_counter()`, subtracts one reading from another and appends the difference.
    """
    found = []
    for loop in ast.walk(ast.parse(source)):
        if not isinstance(loop, ast.While):
            continue
        called = {c.func.attr for c in ast.walk(loop) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)}
        subtracts = any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub) for n in ast.walk(loop))
        if {"sleep", "append"} <= called and called & {"monotonic", "perf_counter"} and subtracts:
            found.append(loop.lineno)
    return found


def test_no_test_times_the_loop_with_a_ticker_of_its_own() -> None:
    modules = [p for p in repo_files("*.py") if p.is_relative_to(REPO_ROOT / "tests") and p != _LOOP_PAUSE]
    # A floor, so a walk that found nothing cannot pass as "no tickers". 2 274 files on 2026-10-25.
    assert len(modules) > 1_000, f"only {len(modules)} test modules were found — the walk is broken"
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{line}"
        for path in modules
        for line in tickers_in(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "these tests time the event loop with a ticker of their own, so `worst_pause_while`'s refusal "
        "never reaches them and their pause includes full collections over everything the test "
        "process collected. Measure through `tests/loop_pause.worst_pause_while` and mark the test "
        '@pytest.mark.usefixtures("frozen_history"):\n  ' + "\n  ".join(offenders)
    )


def test_the_ticker_finder_sees_the_shape_it_guards() -> None:
    """Known answers: the instrument's own ticker is found; a wait on a deadline is not a ticker."""
    assert len(tickers_in(_LOOP_PAUSE.read_text(encoding="utf-8"))) == 1
    a_wait = textwrap.dedent("""
        async def wait(ready):
            deadline = time.monotonic() + 5
            while not ready() and time.monotonic() - deadline < 0:
                await asyncio.sleep(0.01)
    """)
    assert tickers_in(a_wait) == []


async def _a_turn() -> None:
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_test_outside_frozen_history_is_refused() -> None:
    with pytest.raises(RuntimeError, match="frozen_history"):
        await worst_pause_while(_a_turn)


@pytest.mark.asyncio
@pytest.mark.usefixtures("frozen_history")
async def test_a_test_inside_frozen_history_is_measured() -> None:
    assert await worst_pause_while(_a_turn) >= 0.0


@pytest.mark.asyncio
async def test_a_probe_outside_pytest_measures_the_process_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe run by hand in a worker's container must see that worker's heap, unfrozen."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert await worst_pause_while(_a_turn) >= 0.0


def test_the_history_is_out_of_the_walks_while_frozen_and_back_after() -> None:
    before = [[] for _ in range(3)]  # tracked containers, made before the freeze
    with history_frozen() as frozen:
        during = [[] for _ in range(3)]
        walked = {id(o) for o in gc.get_objects()}
        assert frozen > 0
        assert not any(id(o) in walked for o in before), "the history is still walked by a collection"
        assert all(id(o) in walked for o in during), "the control: what the test builds is walked"
    assert gc.get_freeze_count() == 0
    walked = {id(o) for o in gc.get_objects()}
    assert all(id(o) in walked for o in before), "the history was not given back to the collector"
