"""Every test file that starts a ``WorkflowEnvironment`` is bounded (audit AF-252).

A workflow test does not go red when the workflow is broken in the way this project breaks
it most often. Temporal decodes an activity's or a child's result INSIDE the sandbox before
the coroutine resumes; a decode that raises there fails the workflow TASK, which no
``try/except`` sees and which Temporal retries about once a minute forever. The event loop
stays alive and idle, so nothing inside asyncio times it out. The test does not fail — it
never returns.

``tests/unit/test_orchestrator/conftest.py`` turns that into a red test for the 34 files in
its directory. The 35th lives in ``tests/integration`` and guards itself with its own
``asyncio.wait_for``. Which is fine — and was the whole problem: **the rule existed in two
places and was written down in neither**, so the next such file in a third directory would
have had nothing, and nobody would have noticed until a suite hung in CI.

## Two assertions, because one of them turned out to be nearly free

**Per file:** an ancestor ``conftest.py`` declares the mechanism
(``WALL_CLOCK_CEILING_S``), or the file bounds its own waits (``asyncio.wait_for``).
Demanding one shape would fail a lone integration test that is already correct, and a gate
that fails what is correct gets edited until it stops failing anything.

**Per directory:** a directory holding several workflow-driving files must carry the
directory-wide ceiling. This second assertion exists because a mutation showed the first
one is almost unfalsifiable on its own: renaming the conftest's constant — removing cover
from 33 files at a stroke — left the gate GREEN, since every one of those files happens to
call ``asyncio.wait_for`` somewhere for its own reasons. The weak branch is the right
allowance for a lone file and the wrong one for a directory that already has the
mechanism, so the two cases are now judged apart.

## What this does NOT check

That the bound is on the RIGHT wait, or that its number is sensible. A file could call
``asyncio.wait_for`` on something unrelated and satisfy the per-file half — which is
exactly why the per-directory half is not optional. The check reaches presence of a
mechanism, not its aim.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
TESTS = ROOT / "tests"

#: The name a conftest exports when it arms the directory-wide ceiling. Keyed on the
#: mechanism's own declaration rather than on a directory list, so a ceiling installed
#: somewhere new is recognised without editing this file.
CEILING_DECLARATION = "WALL_CLOCK_CEILING_S"


def _arms_the_ceiling(conftest: pathlib.Path) -> bool:
    """True when *conftest* really ASSIGNS the ceiling — read from the AST, not the text.

    Written this way after a mutation went green against a substring search: renaming only
    the assignment left the name standing in the module docstring and in the handler's
    error message, so the text was still there while the mechanism was gone. Prose about a
    mechanism is not the mechanism, and the file explaining one is exactly where its name
    appears.
    """
    if not conftest.is_file():
        return False
    try:
        tree = ast.parse(conftest.read_text(encoding="utf-8"))
    except SyntaxError:  # pragma: no cover - a broken conftest arms nothing
        return False
    return any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == CEILING_DECLARATION
            for t in node.targets
        )
        for node in tree.body
    )


def _starts_a_workflow_environment(tree: ast.AST) -> bool:
    return any(
        (isinstance(n, ast.Name) and n.id == "WorkflowEnvironment")
        or (isinstance(n, ast.Attribute) and n.attr == "WorkflowEnvironment")
        for n in ast.walk(tree)
    )


def _bounds_its_own_waits(tree: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Attribute) and n.attr == "wait_for"
        for n in ast.walk(tree)
    )


def _covered_by_a_conftest(path: pathlib.Path) -> bool:
    """True when some directory from *path* up to ``tests/`` arms the ceiling."""
    for parent in [path.parent, *path.parents]:
        if _arms_the_ceiling(parent / "conftest.py"):
            return True
        if parent == TESTS:
            break
    return False


def _drivers() -> list[pathlib.Path]:
    found: list[pathlib.Path] = []
    for path in sorted(TESTS.rglob("test_*.py")):
        if "__pycache__" in str(path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:  # pragma: no cover
            continue
        if _starts_a_workflow_environment(tree):
            found.append(path)
    return found


DRIVERS = _drivers()


#: This file. It NAMES ``WorkflowEnvironment`` in a string literal and starts none, so the
#: text derivation below sees it and the AST derivation correctly does not. Excluded from
#: both sides rather than tolerated as a difference: the instrument is not its own subject.
_SELF = pathlib.Path(__file__).resolve()


def _drivers_by_text() -> list[pathlib.Path]:
    """The same population, derived a second way — by reading, not by parsing.

    Shares no pattern with :func:`_starts_a_workflow_environment`, which is the point: a
    floor proves the walk found SOMETHING, and only a second derivation proves it found
    what the first one should have. If the AST predicate is narrowed by a future edit —
    one branch of the ``or`` dropped, ``ast.walk`` swapped for ``ast.iter_child_nodes`` —
    the counts part company and this says so.
    """
    return [
        path for path in sorted(TESTS.rglob("test_*.py"))
        if "__pycache__" not in str(path)
        and path.resolve() != _SELF
        and "WorkflowEnvironment" in path.read_text(encoding="utf-8", errors="replace")
    ]


def test_the_walk_found_the_workflow_tests() -> None:
    """Without this, a walk that matched nothing would make the check below vacuous."""
    assert len(DRIVERS) >= 20, f"only {len(DRIVERS)} files start a WorkflowEnvironment"


def test_two_independent_derivations_find_the_same_files() -> None:
    """Completeness is a comparison of two sets, never a number against a constant.

    The floor above would stay green if the AST predicate silently matched half of what it
    should — the shape recorded in `knowledge/note/6092a0e1…`, where a floor of five passed
    on five documents out of seven and 359 closures were invisible.
    """
    by_ast, by_text = set(DRIVERS), set(_drivers_by_text())
    assert by_text, "the text derivation found nothing — it can no longer contradict anything"
    missed = sorted(str(p.relative_to(TESTS)) for p in by_text - by_ast)
    assert not missed, (
        "these files name WorkflowEnvironment and the AST walk did not recognise them, so "
        "they are judged by nothing:\n  " + "\n  ".join(missed)
    )


#: Above this many workflow-driving files in one directory, self-bounding is no longer a
#: sufficient answer: the directory is a workflow-test directory and owes the mechanism
#: that covers files nobody has written yet.
CEILING_IS_OWED_ABOVE = 2


def test_a_directory_of_workflow_tests_carries_the_ceiling() -> None:
    """The per-file check alone is nearly unfalsifiable — see the module docstring."""
    crowded = {
        d: n for d, n in
        ((p.parent, sum(1 for q in DRIVERS if q.parent == p.parent)) for p in DRIVERS)
        if n > CEILING_IS_OWED_ABOVE
    }
    assert crowded, (
        "no directory holds more than one or two workflow-driving files — either the walk "
        "is broken or this assertion has nothing left to guard"
    )
    bare = sorted(
        f"{d.relative_to(TESTS)} ({n} files)"
        for d, n in crowded.items()
        if not _arms_the_ceiling(d / "conftest.py")
    )
    assert not bare, (
        "these directories drive several workflows and do not arm the directory-wide "
        f"ceiling ({CEILING_DECLARATION} in their conftest), so the next file written "
        "there gets no bound at all:\n  " + "\n  ".join(bare)
    )


@pytest.mark.parametrize("driver", DRIVERS, ids=lambda p: str(p.relative_to(TESTS)))
def test_a_workflow_test_cannot_hang_the_suite(driver: pathlib.Path) -> None:
    tree = ast.parse(driver.read_text(encoding="utf-8", errors="replace"))
    assert _covered_by_a_conftest(driver) or _bounds_its_own_waits(tree), (
        f"{driver.relative_to(TESTS)} starts a WorkflowEnvironment with no bound. A "
        "workflow task that cannot activate is retried forever and this test would never "
        "return — the suite hangs instead of reporting. Put the file under a directory "
        f"whose conftest declares {CEILING_DECLARATION} (see "
        "tests/unit/test_orchestrator/conftest.py), or wrap its waits in "
        "asyncio.wait_for."
    )
