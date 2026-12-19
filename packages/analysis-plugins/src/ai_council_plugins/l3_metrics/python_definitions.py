"""Python definition identities shared by metrics and communication detection."""

from __future__ import annotations

import ast
from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

_Def = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
_FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef
_OVERLOAD_DECORATORS = frozenset({"overload", "typing.overload", "typing_extensions.overload"})
_PROPERTY_DECORATORS = frozenset({"property", "cached_property", "functools.cached_property"})


def _decorator_names(node: _FunctionDef) -> list[str]:
    return [
        dotted_name(d.func if isinstance(d, ast.Call) else d) or "" for d in node.decorator_list
    ]


def _property_role(node: _FunctionDef) -> str | None:
    """`getter` for `@property`, `accessor` for `@name.setter` / `.deleter` / `.getter`, else None."""
    for name in _decorator_names(node):
        if name in _PROPERTY_DECORATORS:
            return "getter"
        owner, _, role = name.rpartition(".")
        if owner == node.name and role in ("setter", "deleter", "getter"):
            return "accessor"
    return None


def bound_entities(defined: Sequence[_Def]) -> list[tuple[_Def, tuple[_FunctionDef, ...]]]:
    """Each name a scope binds to a class or function — one entity, one node — with the definition that
    is it and the definitions that add to it, in the order the names first appear.

    Python binds a name to its last definition, so a name defined twice is the second. Two cases are
    one entity written in several definitions: `@overload` stubs, which the implementation stands for
    (the last stub, in a stub file without one), and a property, whose setter and deleter add to its
    getter. Measured 2026-10-01: serena 13 and ai_council 2 rows written into another's node."""
    groups: dict[str, list[_Def]] = {}
    for node in defined:
        groups.setdefault(node.name, []).append(node)
    bound: list[tuple[_Def, tuple[_FunctionDef, ...]]] = []
    for group in groups.values():
        functions = [n for n in group if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        if len(group) == 1 or len(functions) != len(group):
            bound.append((group[-1], ()))
        else:
            bound.append(_bound_function(functions))
    return bound


def _bound_function(functions: list[_FunctionDef]) -> tuple[_FunctionDef, tuple[_FunctionDef, ...]]:
    getter = next((f for f in functions if _property_role(f) == "getter"), None)
    if getter is not None:
        return getter, tuple(f for f in functions if f is not getter and _property_role(f) == "accessor")
    implementations = [f for f in functions if not set(_decorator_names(f)) & _OVERLOAD_DECORATORS]
    return (implementations or functions)[-1], ()


def dotted_name(node: ast.expr) -> str | None:
    """Reconstruct a dotted name from an AST expression (e.g., attr.s → 'attr.s')."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return None


def function_fqn(project_id: str, module: str, qualified_name: str) -> str:
    return f"{project_id}::python_function/{module}.{qualified_name}"


def scoped_definitions(tree: ast.Module) -> Iterator[tuple[_Def, str]]:
    """Yield definitions with their lexical owner, using Python's qualified-name convention."""
    pending: deque[tuple[ast.AST, str]] = deque([(tree, "")])
    while pending:
        node, prefix = pending.popleft()
        if isinstance(node, ast.ClassDef):
            yield node, prefix
            prefix = f"{prefix}{node.name}."
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node, prefix
            prefix = f"{prefix}{node.name}.<locals>."
        pending.extend((child, prefix) for child in ast.iter_child_nodes(node))


def walk_function_scope(function: _FunctionDef) -> Iterator[ast.AST]:
    """Visit statements in the function body without descending into other definitions."""
    pending: list[ast.AST] = list(reversed(function.body))
    while pending:
        node = pending.pop()
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield node
            pending.extend(reversed(list(ast.iter_child_nodes(node))))
