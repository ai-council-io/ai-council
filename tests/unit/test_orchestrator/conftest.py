"""Every test in this directory runs under a wall-clock ceiling.

A workflow test does not fail when the workflow is broken in the way this package is most
often broken. Temporal decodes an activity's or a child's result INSIDE the workflow
sandbox, before the coroutine resumes; when that decode raises — a hint narrower than the
payload, or a nested annotation whose defining module the sandbox does not hold — the
workflow TASK fails. No ``try/except`` in the workflow sees it, nothing is marked failed,
and Temporal retries the task about once a minute forever. The test does not go red. It
never returns.

Two files had noticed and defended themselves individually
(``test_branch_overlay_sweep.py``, ``test_analyze_project_modes.py``, each with its own
30-second constant and its own paragraph explaining why). Twenty-nine others spin up a
``WorkflowEnvironment`` with no bound at all, and the next one written would have had none
either — a per-file rule is remembered, not enforced. So the bound lives here, where it
covers every file in the directory including the ones that do not exist yet.

## Why a signal and not ``asyncio``

The hang is a coroutine that never resumes: the event loop is alive and idle, so nothing
inside asyncio can time it out from the inside. ``SIGALRM`` is delivered to the main thread
and raises through the blocked ``run_until_complete`` — verified against
``await asyncio.Event().wait()``, which is exactly how a stuck workflow test blocks.
``pytest-timeout`` would do the same thing, and is not a dependency of this repository;
this is fifteen lines rather than a new package on every install.

## The number

120 seconds. The slowest test in this directory takes about six
(``--durations`` over the whole directory: 5.7 s), so the ceiling is twenty times the real
worst case — it cannot flake — while the failure it catches is infinite, so any finite
number separates them. Raising it for one test is a marker, not an edit here.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from tests.unit.never_awaited_gate import arm_never_awaited_gate

#: Twenty times the slowest test in this directory. See the module docstring.
WALL_CLOCK_CEILING_S = 120.0


class WallClockCeilingError(AssertionError):
    """Raised in place of a hang, so the suite reports rather than waits."""


def _fire(signum: int, frame: object) -> None:  # noqa: ARG001 — signal handler shape
    raise WallClockCeilingError(
        f"this test ran past {WALL_CLOCK_CEILING_S:.0f}s and was stopped. In this "
        "directory that usually means a workflow task cannot activate: Temporal decodes "
        "an activity or child result inside the workflow sandbox, and a decode that "
        "raises there fails the TASK, which no `try/except` catches and which Temporal "
        "retries forever — so the run neither finishes nor errors. Check the result "
        "annotation against the payload (test_an_activity_result_must_decode_in_the_"
        "workflow.py) and the sandbox's imports (test_a_decoded_type_resolves_inside_"
        "the_sandbox.py). If the test is legitimately this slow, mark it "
        "`@pytest.mark.wall_clock_ceiling(seconds)`.",
    )


def _ceiling_for(request: pytest.FixtureRequest) -> float:
    marker = request.node.get_closest_marker("wall_clock_ceiling")
    if marker is None:
        return WALL_CLOCK_CEILING_S
    return float(marker.args[0])


@pytest.fixture(autouse=True)
def _a_hang_is_a_failure(request: pytest.FixtureRequest) -> Iterator[None]:
    """Turn "never returns" into "reports", for every test in this directory.

    Skipped where the mechanism does not exist — a non-main thread, or a platform without
    ``SIGALRM``. That is a real gap rather than a hidden one: `test_the_ceiling_is_armed`
    fails on any platform this project actually runs its suite on.
    """
    armable = (
        hasattr(signal, "SIGALRM")
        and threading.current_thread() is threading.main_thread()
    )
    if not armable:  # pragma: no cover — not the platform this suite runs on
        yield
        return

    previous = signal.signal(signal.SIGALRM, _fire)
    signal.setitimer(signal.ITIMER_REAL, _ceiling_for(request))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "wall_clock_ceiling(seconds): raise this test's wall-clock ceiling above the "
        "directory default",
    )


#: What every ``except Exception`` in ``AnalyzeProjectWorkflow`` says when it
#: swallows a step it declared non-critical.
_SWALLOWED_MARKER = "(non-critical)"


@pytest.fixture(autouse=True)
def _a_swallowed_step_is_a_failed_test(
    caplog: pytest.LogCaptureFixture, request: pytest.FixtureRequest,
) -> Any:
    """Fail the test if the workflow swallowed a step it calls non-critical.

    This is the gate the 2026-08-18 incident asked for. Step 2.6c
    (``version_project_edges``) was never registered in ``_ALL_ACTIVITIES``, so
    in every run of this file it failed as "activity not registered", was
    swallowed by its own ``except Exception`` and the tests stayed green — the
    step had NO coverage while looking covered, and the bug that stranded seven
    analyses lived exactly there. The same swallow that makes a step
    non-critical in production makes its absence invisible here.

    Derived rather than listed: any step that logs the marker trips this,
    including ones added later. A test that drives a non-critical step into
    failure ON PURPOSE says so with ``@pytest.mark.expects_swallowed_step``.
    """
    caplog.set_level(logging.WARNING)
    yield
    if request.node.get_closest_marker("expects_swallowed_step"):
        return
    # ``get_records("call")``, not ``caplog.records``: this check runs in the
    # TEARDOWN phase, where ``caplog.records`` holds teardown's own records and
    # is therefore always empty — a gate that would have passed on everything.
    swallowed = [
        record.getMessage()
        for record in caplog.get_records("call")
        if _SWALLOWED_MARKER in record.getMessage()
    ]
    assert not swallowed, (
        "the workflow swallowed a step it declares non-critical, so this test "
        "passed without exercising it — register a fake for that activity (and "
        "assert it ran), or mark the test expects_swallowed_step if the failure "
        f"is the subject: {swallowed}"
    )


# A coroutine dropped in this directory fails the test it dies in (tests/unit/never_awaited_gate.py).
# Armed 2026-09-21 (ADR-122): three sat in every run unread, all from the budget gate's stub
# doubles, which answered a server stream with a coroutine nothing could iterate. `__file__` is
# the gate's scope — a session hook is handed the whole run's items, so without it this would arm
# every directory in the suite.
pytest_collection_modifyitems = arm_never_awaited_gate(__file__)
