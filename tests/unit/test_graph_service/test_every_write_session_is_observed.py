"""Every session graph-service opens with writes allowed reports its writes (ADR-228).

The project summary cache (`project_read_cache`) is right only if no write reaches Neo4j past
`observed_session.ObservedSession`. The guarantee sits where sessions are opened, not in a list of
writers: this gate reads the source of every graph-service module and requires that the driver's
`session(...)` is called in exactly one place, `Neo4jRepository._driver_session`; that a write-mode
session is asked for only by `_get_session`; and that `_get_session` hands back an
`ObservedSession`. A new writer that opens its own session fails here by file and line.

Blind spot: a module outside graph-service with its own driver — forbidden by database-per-service,
and outside this gate's population.
"""

from __future__ import annotations

import ast
from pathlib import Path

import graph_service
from graph_service.observed_session import ObservedSession
from graph_service.repository import Neo4jRepository

_SOURCE = Path(graph_service.__file__).parent


def _modules() -> list[Path]:
    modules = sorted(p for p in _SOURCE.rglob("*.py") if "__pycache__" not in p.parts)
    assert len(modules) > 50, f"only {len(modules)} graph-service modules found under {_SOURCE}"
    return modules


def _calls(attribute: str) -> list[tuple[Path, int, str]]:
    """Every `<x>.<attribute>(...)` call, with the function it sits in."""
    found: list[tuple[Path, int, str]] = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == attribute
                ):
                    found.append((path, node.lineno, func.name))
    return found


def _where(calls: list[tuple[Path, int, str]]) -> list[str]:
    return [f"{p.relative_to(_SOURCE)}:{line} in {fn}" for p, line, fn in calls]


def test_the_driver_opens_sessions_in_one_place() -> None:
    opened = [c for c in _calls("session") if c[2] != "_driver_session"]
    assert not opened, f"a session opened past Neo4jRepository._driver_session: {_where(opened)}"
    assert _calls("session"), "no driver session call found at all — the gate reads nothing"


def test_a_session_that_may_write_is_asked_for_only_by_get_session() -> None:
    writing: list[tuple[Path, int, str]] = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_driver_session"
                ):
                    continue
                read_only = next((k.value for k in node.keywords if k.arg == "read_only"), None)
                if not (isinstance(read_only, ast.Constant) and read_only.value is True):
                    writing.append((path, node.lineno, func.name))
    assert [c[2] for c in writing] == ["_get_session"], (
        f"write-mode sessions must come from _get_session alone: {_where(writing)}"
    )


def test_get_session_hands_back_an_observed_session() -> None:
    class _Driver:
        def session(self, **_: object) -> object:
            return object()

    repo = Neo4jRepository(driver=_Driver())  # type: ignore[arg-type]
    assert isinstance(repo._get_session(), ObservedSession)
