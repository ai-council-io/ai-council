"""No test waits by hand on a file another process writes, or keeps a `wait_until` of its own.

2026-10-25: twenty loops in thirteen files each spelled the same wait their own way — a stand-in
`curl`'s record, a pid file, a server's "listening on", a process leaving `/proc` — and five
functions in four files were private copies of `wait_until`. One loop stopped at the first
non-empty read of a record its hook writes one body at a time, so in the full suite it read the gap
between two POSTs and reported a body as never sent; its sibling had been fixed for that race
earlier, in its own copy. Two waited only for the file to EXIST and then read its contents, and
seven spelled their patience as a count of polls. `tests/waiting.py` keeps the properties once — the
budget is time, the accepted reading is the returned one, the failure quotes what it last saw, a
line still being written is not a record — and this gate keeps a new copy from being written
beside it. Run over the files as they were before that change, it names all twenty-five.

## What it finds

1. A loop (`for`, `async for`, `while`) that sleeps and reads a file, either in its own body or
   through a function of the same module that it calls (one hop — the shape of a private
   `_eventually` that polls a private `_recorded`). A file read is a call named `read_text`,
   `read_bytes`, `exists`, `is_file`, `stat` or `getsize`, or the builtin `open`.
2. A function whose loop sleeps and calls one of the function's own parameters — a private
   `wait_until`, whatever it is handed to wait on. A thin wrapper that binds a module's budget or
   evidence and calls the helper is not one.

A check that something did NOT happen is neither: it sleeps a quiet window and reads once, with
no loop, because nothing arriving can end such a wait early.

## What it cannot see

- a read through a function of another module, or two hops away;
- a wait spelled without a loop — recursion, a callback, a `pytest` plugin;
- a loop that sleeps and asks something other than a file or a parameter: a socket, a queue, an
  asyncio task, a fake's counter read from module state. On 2026-10-25 the tests held 99 sleeping
  loops in 66 files; the 25 above were moved onto the helper, the rest wait on other things and
  are not judged here.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

from tests.unit.repo_files import REPO_ROOT, repo_files

#: The one module allowed to poll: it is what every other test waits through.
_THE_HELPER = REPO_ROOT / "tests" / "waiting.py"

_FILE_READS = frozenset({"read_text", "read_bytes", "exists", "is_file", "stat", "getsize"})


def _called_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ""


def _reads_a_file(names: set[str]) -> bool:
    return bool(names & _FILE_READS) or "open" in names


def _names_called_in(node: ast.AST) -> set[str]:
    return {_called_name(call) for call in ast.walk(node) if isinstance(call, ast.Call)}


def _parameters(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = fn.args
    return {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}


def private_wait_helpers(source: str) -> list[str]:
    """Functions in *source* that are their own `wait_until`: a loop that sleeps and asks a parameter.

    Whatever such a function is handed to wait on, it is a second copy of the shared helper, and
    each copy decides the budget, the clock and the failure message in its own way.
    """
    found = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = _parameters(fn)
        for loop in ast.walk(fn):
            if not isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
                continue
            calls = [c for c in ast.walk(loop) if isinstance(c, ast.Call)]
            asks_a_parameter = any(isinstance(c.func, ast.Name) and c.func.id in params for c in calls)
            if asks_a_parameter and "sleep" in {_called_name(c) for c in calls}:
                found.append(f"{fn.name}:{fn.lineno}")
                break
    return found


def hand_polls(source: str) -> list[int]:
    """Line numbers of the loops in *source* that sleep and read a file."""
    tree = ast.parse(source)
    local_readers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _reads_a_file(_names_called_in(node))
    }
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            continue
        names = _names_called_in(node)
        if "sleep" in names and (_reads_a_file(names) or names & local_readers):
            found.append(node.lineno)
    return found


def _test_modules() -> list[Path]:
    tests_root = REPO_ROOT / "tests"
    return [
        path for path in repo_files("*.py")
        if path.is_relative_to(tests_root) and path != _THE_HELPER
    ]


def test_no_test_polls_a_file_in_a_loop_of_its_own() -> None:
    modules = _test_modules()
    # A floor, so a population that came back empty (git not answering, a moved root) cannot pass
    # as "no loops found". Measured 2026-10-25: 2 274 Python files under tests/.
    assert len(modules) > 1_000, f"only {len(modules)} test modules were found — the walk is broken"

    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{line}"
        for path in modules
        for line in hand_polls(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "these loops wait on a file another process writes, by hand. Wait through "
        "`tests/waiting.py` instead — `wait_for_value_blocking(lambda: json_records(path), "
        "accept, what)` (or `wait_for_value` in an async test): it waits for what the test "
        "asserts, by time, returns the reading it accepted, and does not count a line still "
        "being written:\n  " + "\n  ".join(offenders)
    )


def test_no_test_keeps_a_wait_until_of_its_own() -> None:
    offenders = [
        f"{path.relative_to(REPO_ROOT)}:{name}"
        for path in _test_modules()
        for name in private_wait_helpers(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "these functions are a private copy of `tests/waiting.py`: a loop that sleeps and asks the "
        "condition it was handed. Call `wait_until` / `wait_until_blocking` (or `wait_for_value*` "
        "when the caller needs the reading) instead; a function binding a module's own budget or "
        "evidence may stay, as long as it calls the helper rather than looping:\n  "
        + "\n  ".join(offenders)
    )


class TestTheWaitHelperFinderAnswersKnownCases:
    def test_a_private_wait_until_is_found(self) -> None:
        source = textwrap.dedent("""
            async def _wait_for(predicate, timeout=30.0):
                deadline = loop.time() + timeout
                while loop.time() < deadline:
                    if predicate():
                        return
                    await asyncio.sleep(0.05)
        """)
        assert private_wait_helpers(source) == ["_wait_for:2"]

    def test_a_thin_wrapper_over_the_helper_is_not_found(self) -> None:
        source = textwrap.dedent("""
            async def _wait_for(predicate):
                await wait_until(predicate, "the queue to get there", evidence=_queue_trace)
        """)
        assert private_wait_helpers(source) == []

    def test_a_sleeping_loop_that_asks_no_parameter_is_not_judged(self) -> None:
        source = textwrap.dedent("""
            async def ticker(stop):
                while not STOP.is_set():
                    await asyncio.sleep(0.01)
        """)
        assert private_wait_helpers(source) == []


class TestTheFinderAnswersKnownCases:
    """Controls with answers known before the run, so a finder that finds nothing cannot pass."""

    def test_a_loop_that_sleeps_and_reads_a_file_is_found(self) -> None:
        source = textwrap.dedent("""
            def wait(path):
                for _ in range(100):
                    if path.exists() and path.read_text().strip():
                        break
                    time.sleep(0.05)
        """)
        assert hand_polls(source) == [3]

    def test_a_read_one_function_away_is_found(self) -> None:
        source = textwrap.dedent("""
            def _recorded(path):
                return path.read_text().splitlines() if path.exists() else []

            def _eventually(path, until):
                while True:
                    posted = _recorded(path)
                    if until(posted):
                        return posted
                    time.sleep(0.05)
        """)
        assert hand_polls(source) == [6]

    def test_an_async_wait_on_a_marker_is_found(self) -> None:
        source = textwrap.dedent("""
            async def wait(marker):
                for _ in range(20):
                    await asyncio.sleep(0.05)
                    if marker.exists() and marker.stat().st_size > 0:
                        break
        """)
        assert hand_polls(source) == [3]

    def test_a_wait_through_the_helper_is_not_found(self) -> None:
        source = textwrap.dedent("""
            def run(path):
                return wait_for_value_blocking(lambda: json_records(path), bool, "a record")
        """)
        assert hand_polls(source) == []

    def test_a_sleeping_loop_that_reads_no_file_is_not_judged(self) -> None:
        source = textwrap.dedent("""
            async def drain(queue):
                while queue.empty():
                    await asyncio.sleep(0.01)
        """)
        assert hand_polls(source) == []

    def test_a_loop_that_reads_files_without_sleeping_is_not_judged(self) -> None:
        source = textwrap.dedent("""
            def collect(paths):
                for path in paths:
                    if path.exists():
                        yield path.read_text()
        """)
        assert hand_polls(source) == []
