"""Waiting for something another task or process does, bounded by TIME — one place for every test.

## Why this exists

Five copies of one polling loop lived across two files, each spelling its patience as an
iteration count — ``for _ in range(200): await asyncio.sleep(0.01)``. That reads as "wait two
seconds" and is two seconds only on an idle machine: every one of these waits sits in front of
a `WorkflowEnvironment` test server, a worker and an activity, all real subprocesses competing
with whatever else the run is doing.

Measured 2026-08-24: `test_only_a_resumable_turn_carries_a_recovery_brief` failed inside the
full 15 962-test suite and passed on its own, on a tree that provably did not move during the
run. Nothing was broken — the dispatch simply arrived later than two seconds under load.

The same class, one road over (2026-10-25): twenty loops in thirteen files waited by hand on what
another process writes — a stand-in `curl`'s record of what a detached hook POSTed, a pid file, a
server's "listening on", a process leaving `/proc` — and five functions in four files were private
copies of `wait_until`. One loop stopped at the first non-empty read, and the hook it watched POSTs
its bodies one at a time: in the full suite the read landed between two POSTs, and the test said
the second body never reached the wire. The sibling test had been fixed for exactly that race
earlier, in its own copy of the loop. So the waiting lives here now, and
`tests/unit/test_shared/test_no_test_waits_on_a_file_by_hand.py` fails a test that writes a wait
of its own.

## What every wait here keeps

- **The budget is wall-clock, and generous.** It is a HANG detector, not a load detector: an
  event that normally lands in milliseconds is given far more room than any load should need, so
  the assertion fires only when the thing genuinely never happens. This is not "the instinct on a
  timeout is to raise the timeout" — that criticism is about hiding an algorithmic cost behind
  patience, and there is none here: the awaited work is the same work either way, and only the
  observer's deadline was wrong.
- **It waits for what the test asserts, and returns that reading.** `wait_for_value` hands back
  the reading `accept` approved, never a second read taken after it — see its docstring.
- **The failure message carries the budget in seconds and the last reading.** A message saying
  only "expected 3, got 2" cannot tell a reader whether the event never happens or merely had not
  happened yet, and those lead to opposite repairs.

A wait for something NOT to happen does not belong here: a quiet subject proves nothing by its
quiet. Wait for a control that is sure to arrive after it instead, as
`test_agent_telemetry_hook.py::test_outside_a_council_project_nothing_leaves_the_machine` does.

## Reading a file another process writes

`file_text` reads a file that may not exist yet. `finished_lines` and `json_records` read a
line-per-record file and count only FINISHED lines: a writer appends a body and its newline in
one write or in two, so an unterminated tail is a write in progress, not a record, while a
finished line that is not JSON will never become one and is refused by its line number. The
same goes for a file's mere existence: a stand-in's `>>` creates the file before it writes the
line, so "the file is there" is not "the record is there".
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")

#: A HANG budget, and deliberately not a measured margin — saying "far more room than any load
#: needs" would be a claim with no number behind it. What IS measured: two seconds was not
#: enough once inside a 15 962-test run, and thirty has not been reached. If it ever is, that
#: is a hang to investigate, not a number to raise.
WAIT_BUDGET_S = 30.0

#: How often the predicate is asked. Unchanged from the loops this replaced — the cost of a
#: poll is not what was wrong with them.
POLL_INTERVAL_S = 0.01

#: How much of the last reading a failure quotes: enough to tell "nothing" from "the wrong thing".
_QUOTED_READING_CHARS = 2_000


#: What a predicate wait could see when it gave up: nothing unless the caller says what to read.
Evidence = Callable[[], object] | None


def _quoted(value: object) -> str:
    return repr(value)[:_QUOTED_READING_CHARS]


def _never_happened(what: str, budget_s: float, seen: str = "") -> AssertionError:
    return AssertionError(
        f"waited {budget_s:g}s for {what} and it never happened.{seen} If this is the first time "
        f"you have seen it, check whether the run was under load: a wait that expires here is a "
        f"hang, not a slow machine.",
    )


def _last_reading(value: object) -> str:
    return f" The last reading was: {_quoted(value)}."


def _what_it_could_see(evidence: Evidence) -> str:
    """A predicate has no reading of its own; *evidence* is the state its caller wants quoted."""
    return f" What the test could see: {_quoted(evidence())}." if evidence is not None else ""


async def wait_until(
    predicate: Callable[[], bool],
    what: str,
    *,
    budget_s: float = WAIT_BUDGET_S,
    evidence: Evidence = None,
) -> None:
    """Block until *predicate* holds, or fail saying what was awaited and for how long.

    The predicate is asked BEFORE the deadline is checked, so a condition that becomes true in
    the same instant the budget expires still passes — a race a test should never lose.
    *evidence*, when given, is read once the budget has run out and quoted in the failure.
    """
    deadline = time.monotonic() + budget_s
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise _never_happened(what, budget_s, _what_it_could_see(evidence))
        await asyncio.sleep(POLL_INTERVAL_S)


async def wait_until_awaited(
    predicate: Callable[[], Awaitable[bool]],
    what: str,
    *,
    budget_s: float = WAIT_BUDGET_S,
    evidence: Evidence = None,
) -> None:
    """`wait_until` for a condition that must itself be awaited — a workflow query, say."""
    deadline = time.monotonic() + budget_s
    while True:
        if await predicate():
            return
        if time.monotonic() >= deadline:
            raise _never_happened(what, budget_s, _what_it_could_see(evidence))
        await asyncio.sleep(POLL_INTERVAL_S)


async def wait_for_value(
    read: Callable[[], T],
    accept: Callable[[T], bool],
    what: str,
    *,
    budget_s: float = WAIT_BUDGET_S,
) -> T:
    """Wait for a reading that satisfies *accept*, and return THAT reading.

    The one this exists for: a caller that both waits on a growing list and then asserts on
    its exact contents. Written as `wait_until(...)` followed by a fresh read, the check and
    the returned value are two separate observations, and the list can grow between them —
    which turns a deliberate duplicate (a deferred turn re-offered until it can run) into a
    failed equality assertion, intermittently.

    That race was introduced 2026-08-24 by the very change that removed the poll-count budget,
    and found by session 0d reading the diff rather than the tests, which stayed green. The
    original loop was safe by accident: it took ONE snapshot, tested it and returned it. Here
    that is made explicit, so the next edit cannot lose it again by moving a line.
    """
    deadline = time.monotonic() + budget_s
    while True:
        value = read()
        if accept(value):
            return value
        if time.monotonic() >= deadline:
            raise _never_happened(what, budget_s, _last_reading(value))
        await asyncio.sleep(POLL_INTERVAL_S)


def wait_until_blocking(
    predicate: Callable[[], bool],
    what: str,
    *,
    budget_s: float = WAIT_BUDGET_S,
    evidence: Evidence = None,
) -> None:
    """`wait_until` for a test with no event loop: sleeps the thread between polls."""
    deadline = time.monotonic() + budget_s
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise _never_happened(what, budget_s, _what_it_could_see(evidence))
        time.sleep(POLL_INTERVAL_S)


def wait_for_value_blocking(
    read: Callable[[], T],
    accept: Callable[[T], bool],
    what: str,
    *,
    budget_s: float = WAIT_BUDGET_S,
) -> T:
    """`wait_for_value` for a test with no event loop: the accepted reading is the returned one."""
    deadline = time.monotonic() + budget_s
    while True:
        value = read()
        if accept(value):
            return value
        if time.monotonic() >= deadline:
            raise _never_happened(what, budget_s, _last_reading(value))
        time.sleep(POLL_INTERVAL_S)


def file_text(path: Path) -> str:
    """What *path* holds now, or ``""`` while its writer has not created it (or has removed it)."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _finished(text: str) -> str:
    """*text* up to and including its last newline: what comes after it is a write in progress."""
    return text[: text.rfind("\n") + 1]


def finished_lines(path: Path) -> list[str]:
    """The newline-terminated, non-blank lines of a file another process is appending to."""
    return [line for line in _finished(file_text(path)).splitlines() if line.strip()]


def json_records(path: Path) -> list[Any]:
    """The finished records of a line-per-record JSON file another process is appending to.

    Only newline-terminated lines count: the tail after the last newline is a write in progress.
    Blank lines are skipped. A finished line that is not JSON raises `ValueError` naming the file
    and the line — it will never become a record, so waiting on it would only hide what broke.
    """
    records: list[Any] = []
    for number, line in enumerate(_finished(file_text(path)).splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as exc:
            raise ValueError(f"{path}: line {number} is not JSON: {line!r}") from exc
    return records
