"""A reader's coordinates reach the visibility rule as one value, `visibility.ReaderLine` (BR-3.3c).

Where a reader stands is four coordinates — branch, repository, task stand and the measured base
(``merge-base(HEAD, default branch)``, ADR-233). While they travelled as separate keywords, the fourth
had to be added to every reader one by one, and a reader that missed it would have read the default
line by the stored fork while its neighbours cut it by the base: the selective lie invariant 1 of
program BR forbids. As one value, a coordinate added to `ReaderLine` reaches every reader at once.

The population is derived from the source of ``graph_service``, not listed: every function that calls
`visibility.read_scope` or `visibility.scope_for_read`, and every function that calls one of those,
transitively by name. None of them may take ``branch``, ``repo_id``, ``task_id`` or ``base`` as a
parameter — only ``line``.

What it does not see: a reader that reaches the rule through a callback or a name bound at run time
(``claim_delivery.deliver`` takes ``read_inherited``), and coordinates smuggled inside another value.
The servicer methods are outside it by construction — they take a request, and build the line there.
"""

from __future__ import annotations

import ast
from pathlib import Path

import graph_service

_SOURCE = Path(graph_service.__file__).parent
_RULE = {"read_scope", "scope_for_read"}
_COORDINATES = {"branch", "repo_id", "task_id", "base"}


def _functions() -> dict[str, list[tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef]]]:
    """Module-level functions and methods by name. A function nested in another is not addressable by name from
    outside it, and its calls are read as its enclosing function's."""
    found: dict[str, list[tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef]]] = {}
    for path in sorted(_SOURCE.rglob("*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"))
        tops = [*module.body, *(n for c in module.body if isinstance(c, ast.ClassDef) for n in c.body)]
        for node in tops:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                found.setdefault(node.name, []).append((path, node))
    return found


def _called(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            func = call.func
            if isinstance(func, ast.Attribute):
                names.add(func.attr)
            elif isinstance(func, ast.Name):
                names.add(func.id)
    return names


def _readers() -> list[tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function that reaches the rule by name, the rule's own two included."""
    functions = _functions()
    reaching = set(_RULE)
    grew = True
    while grew:
        grew = False
        for name, defs in functions.items():
            if name not in reaching and any(_called(node) & reaching for _path, node in defs):
                reaching.add(name)
                grew = True
    return [
        (path, node) for name in sorted(reaching) for path, node in functions.get(name, [])
        if path.name != "servicer.py" and not path.name.endswith("_rpcs.py")
    ]


def _parameters(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    arguments = node.args
    return {a.arg for a in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)}


def test_the_population_is_the_readers_of_the_knowledge_base() -> None:
    """Control: the derivation finds the readers, so an empty population cannot pass the next test."""
    names = {node.name for _path, node in _readers()}
    assert {
        "read_scope", "scope_for_read", "writer_scope", "list_knowledge", "get_knowledge_for_entities",
        "get_context_for_path", "find_knowledge_gaps", "get_ticket_detail",
    } <= names, sorted(names)


def test_no_reader_takes_a_coordinate_of_its_own() -> None:
    loose = [
        f"{path.relative_to(_SOURCE.parent)}::{node.name}({', '.join(sorted(_parameters(node) & _COORDINATES))})"
        for path, node in _readers() if _parameters(node) & _COORDINATES
    ]
    assert not loose, (
        "These readers take a coordinate of the reader as a parameter of their own; take "
        "`line: visibility.ReaderLine` instead, so a coordinate added to the line reaches them too:\n  "
        + "\n  ".join(loose)
    )


def test_the_line_carries_the_measured_base() -> None:
    """The fourth coordinate is the line's own field, and a writer's line is a reader's line."""
    from graph_service.domain import visibility  # noqa: PLC0415

    assert visibility.ReaderLine(base="a" * 40).base == "a" * 40
    assert issubclass(visibility.WriterLine, visibility.ReaderLine)
