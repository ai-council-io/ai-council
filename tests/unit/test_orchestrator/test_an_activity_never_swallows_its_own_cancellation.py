"""No code an orchestrator activity runs turns the activity's own cancellation into something else.

Inside a Temporal activity, ``asyncio.CancelledError`` is Temporal speaking: the attempt's
``start_to_close`` ran out, its heartbeat went quiet, or its workflow was cancelled. A handler that
catches it and does not re-raise does one of two things, both measured in this package on
2026-09-21 (``seed_knowledge_from_history``):

* returns a value — the cancellation request is CONSUMED, every later ``await`` proceeds normally,
  and the activity keeps working after Temporal has given up on it;
* raises something else — the attempt leaves as a failure whose cause names the wrong thing
  ("git log timed out" for a cancelled seed).

The population is DERIVED the same way the subprocess-wait gate derives it (the activities plus
every ``ai_council_shared`` module they import, transitively), so a new helper is covered without
anybody naming it. The only accepted shape is a handler that re-raises the same exception with a
bare ``raise`` — the one form that also lets a cleanup step run first.

## What this gate cannot see

A cancellation swallowed by a broad ``except BaseException`` (it names no ``CancelledError``); a
``contextlib.suppress(asyncio.CancelledError)``; a task whose result is never awaited. Workflows are
out of scope on purpose: there ``temporalio.exceptions.CancelledError`` is an activity's outcome
the workflow decides about, not the workflow's own cancellation.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

import pytest

from tests.unit.test_orchestrator.test_subprocess_waits_are_bounded_by_the_allowance import (
    _module_closure,
)


def _names_cancelled_error(node: ast.expr | None) -> bool:
    if node is None:
        return False
    names = node.elts if isinstance(node, ast.Tuple) else [node]
    return any(
        (isinstance(n, ast.Attribute) and n.attr == "CancelledError")
        or (isinstance(n, ast.Name) and n.id == "CancelledError")
        for n in names
    )


def _reraises(handler: ast.ExceptHandler) -> bool:
    """A bare ``raise`` somewhere in the handler's own body (not in a nested function)."""
    pending: list[ast.AST] = list(handler.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Raise) and node.exc is None:
            return True
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        pending.extend(ast.iter_child_nodes(node))
    return False


@dataclass(frozen=True)
class _Handler:
    module: str
    line: int
    text: str
    reraises: bool


def _handlers(module: str, source: str) -> list[_Handler]:
    return [
        _Handler(module, node.lineno, ast.unparse(node).splitlines()[0], _reraises(node))
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ExceptHandler) and _names_cancelled_error(node.type)
    ]


_PLANTED = '''
import asyncio

async def swallows():
    try:
        await asyncio.sleep(1)
    except (TimeoutError, asyncio.CancelledError):
        return None

async def converts():
    try:
        await asyncio.sleep(1)
    except asyncio.CancelledError as exc:
        raise RuntimeError("timed out") from exc

async def reraises():
    try:
        await asyncio.sleep(1)
    except asyncio.CancelledError:
        cleanup = 1
        raise
'''


def test_the_instrument_catches_what_it_is_for() -> None:
    """Positive control: both planted swallowing shapes are flagged, the re-raise passes."""
    verdicts = [h.reraises for h in _handlers("planted", _PLANTED)]

    assert verdicts == [False, False, True]


def test_no_activity_code_swallows_its_own_cancellation(capsys: pytest.CaptureFixture[str]) -> None:
    sources = _module_closure()
    handlers = [h for name, source in sources.items() for h in _handlers(name, source)]
    with capsys.disabled():
        print(f"\ncancellation gate: {len(sources)} modules, {len(handlers)} CancelledError handlers")
        for h in handlers:
            print(f"  {h.module}:{h.line} — {'re-raises' if h.reraises else 'SWALLOWS'}")
    assert len(sources) >= 50, f"only {len(sources)} modules in the closure — is the walk broken?"  # noqa: PLR2004
    offenders = [h for h in handlers if not h.reraises]
    assert not offenders, "\n".join(
        f"{h.module}:{h.line} `{h.text}` catches CancelledError and does not re-raise it — inside "
        "an activity that is Temporal cancelling the attempt. Catch TimeoutError alone, or "
        "re-raise with a bare `raise` after any cleanup."
        for h in offenders
    )
