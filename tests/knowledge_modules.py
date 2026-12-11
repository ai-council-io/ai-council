"""The modules graph-service's knowledge domain is made of (RF-2.6).

``graph_service.domain.knowledge`` is being split into a package of modules. A gate that derives
its population from ONE module — ``vars(knowledge)`` for the ``KNOWLEDGE_FOR_*_CYPHER`` queries, a
regex over ``knowledge.py`` — stops seeing a constant the day it moves into a sibling module, and
its threshold (``>= 3``, "not empty") does not notice one item fewer. These helpers give a gate
the whole family instead: the module itself and, once it is a package, every module under it.

The family is read from what is IMPORTED, so a copy of the package put first on ``PYTHONPATH`` is
what a gate sees — the mutation runs of the RF program depend on that. A module outside the
package (``provisional``, ``claims``) is not part of the family: a name it exports and the family
imports is seen through the importing module's namespace, as before.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
from pathlib import Path
from types import ModuleType

ROOT = "graph_service.domain.knowledge"


def knowledge_modules() -> tuple[ModuleType, ...]:
    """The family: the root module first, then each module of the package by name."""
    root = importlib.import_module(ROOT)
    found = [root]
    path = getattr(root, "__path__", None)
    if path is not None:
        found += [
            importlib.import_module(info.name)
            for info in sorted(pkgutil.walk_packages(path, f"{ROOT}."), key=lambda i: i.name)
        ]
    return tuple(found)


def knowledge_namespace() -> dict[str, object]:
    """Every name bound in the family, the first binding winning (dunders left out).

    A name bound to two different strings is refused: two modules spelling one constant two
    ways is the drift a split can make, and a gate must not judge whichever copy came first.
    """
    merged: dict[str, object] = {}
    for module in knowledge_modules():
        for name, value in vars(module).items():
            if name.startswith("__"):
                continue
            if name not in merged:
                merged[name] = value
                continue
            seen = merged[name]
            if isinstance(value, str) and isinstance(seen, str) and value != seen:
                raise AssertionError(f"{name} is bound to two different strings in the knowledge modules")
    return merged


def knowledge_sources() -> dict[Path, str]:
    """The source text of every module of the family, keyed by the imported module's file."""
    sources: dict[Path, str] = {}
    for module in knowledge_modules():
        file = Path(module.__file__ or "")
        sources[file] = file.read_text(encoding="utf-8")
    return sources


def knowledge_source() -> str:
    """The family's source as one text, module after module."""
    return "\n".join(knowledge_sources().values())


def knowledge_tree() -> ast.Module:
    """The family's syntax trees as one module: every module's top-level statements, in order.

    For a gate that walks the producer for a function or a shape by name — the walk finds it in
    whichever module it lives. A gate that needs a node's source segment reads
    `knowledge_sources()` module by module instead: a merged tree has no single source text.
    """
    body: list[ast.stmt] = []
    for file, text in knowledge_sources().items():
        body += ast.parse(text, filename=str(file)).body
    return ast.Module(body=body, type_ignores=[])


_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def knowledge_road(name: str) -> tuple[tuple[_FunctionNode, str], ...]:
    """A function of the family and the private steps of its own module it reaches, with source.

    RF-2.7 cut the longest writers into named steps: `update_knowledge` now answers through
    `_update_answer` and writes through `_write_edit`. A gate that reads ONE function's body for
    a key it returns or a query it splices would go blind the moment the line it looks for moves
    one call down. This gives such a gate the road the function takes: its own definition first,
    then every module-level function whose name starts with `_`, defined in the SAME module, that
    it calls by name — and theirs, transitively. A public function it calls is a road of its own,
    and a function of another module is another module's business, so neither is followed.

    Each node comes with the source text of its module, for `ast.get_source_segment`. Raises
    when no module of the family defines `name`: an empty road would make every gate reading it
    green over any producer.
    """
    for file, text in knowledge_sources().items():
        tree = ast.parse(text, filename=str(file))
        defined = {
            node.name: node for node in tree.body if isinstance(node, _FunctionNode)
        }
        if name not in defined:
            continue
        road: list[_FunctionNode] = []
        pending = [name]
        while pending:
            current = defined[pending.pop(0)]
            if current in road:
                continue
            road.append(current)
            for sub in ast.walk(current):
                if (
                    isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                    and sub.func.id.startswith("_") and sub.func.id in defined
                ):
                    pending.append(sub.func.id)
        return tuple((node, text) for node in road)
    raise AssertionError(f"no module of the knowledge family defines {name}")


def knowledge_road_dicts(name: str) -> list[tuple[str, set[str]]]:
    """Every dict literal on `knowledge_road(name)`, as (the function it sits in, its literal keys).

    For a gate that asks what an ANSWER carries. A road can hold more than one answer —
    `create_knowledge` answers a new entry in `_created_answer` and a found one through
    `_upsert_existing_entry` — and a key present in one of them says nothing about the other. A
    check over the road's text would pass while one answer lost the key (measured RF-2.7: removing
    `delivery_reach` from `_created_answer` left the text check green).
    """
    found: list[tuple[str, set[str]]] = []
    for node, _text in knowledge_road(name):
        for sub in ast.walk(node):
            if isinstance(sub, ast.Dict):
                keys = {
                    k.value for k in sub.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
                found.append((node.name, keys))
    return found


def knowledge_road_calls(name: str, callee: str) -> list[str]:
    """The functions on `knowledge_road(name)` that CALL `callee` by name — a call, not a mention.

    A text check for a name also matches a comment that names it: `create_knowledge` explains
    `infer_patterns_from_text` in a comment, so "the name appears" stayed true with the call gone.
    """
    return [
        node.name for node, _text in knowledge_road(name)
        if any(
            isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == callee
            for sub in ast.walk(node)
        )
    ]


def knowledge_road_source(name: str) -> str:
    """The source of `knowledge_road(name)`, function after function."""
    return "\n\n".join(
        ast.get_source_segment(text, node) or "" for node, text in knowledge_road(name)
    )
