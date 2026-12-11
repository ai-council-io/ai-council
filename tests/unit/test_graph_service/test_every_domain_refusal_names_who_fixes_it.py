"""Every knowledge and convention refusal names who fixes it, and its servicer raises that status.

The population is DERIVED from the source, never listed: a refusal is any `return` of a dict
literal carrying an ``error`` key in `graph_service/domain/knowledge.py` or `conventions.py` (or a
tuple that carries one), and a function "may refuse" when it holds such a return or returns what a
function that may refuse gave it. A new refusal, and a new write that passes one through, is in the
population the day it is written.

Two halves:

1. **The refusal carries a marker** from the servicer's own table (`_REFUSAL_STATUS`): a bare
   ``error`` string is a refusal only a person can read, and the servicer above it cannot act on it.
2. **The servicer raises for it**: every method of `GraphServiceImpl` and of the mixins it is
   assembled from (RF-D1, read off its MRO) that calls a domain function which may refuse passes
   the result through `_refuse` / `_refuse_absent`, or reads every marker that function's refusals
   carry (`delete_convention` and `update_convention` raise their own). A handler moved into a
   mixin stays in the population.

What it cannot see: a refusal built somewhere other than a dict literal (a dict assembled key by
key, or returned from another module), and a servicer that calls the domain through a helper of its
own. Convention: `a-refusal-travels-as-a-status-never-as-a-receipt-in-a-success-body`.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from graph_service.domain import conventions, knowledge
from graph_service.servicer import GraphServiceImpl

from tests.assembled_classes import assembly_modules, first_party_bases
from tests.knowledge_modules import knowledge_modules, knowledge_tree


def _raiser_table() -> tuple[tuple[str, object], ...]:
    """The marker table `_refuse` itself reads, wherever the servicer's assembly imports it from."""
    for module in assembly_modules(GraphServiceImpl):
        raiser = vars(module).get("_refuse")
        if raiser is not None:
            return raiser.__globals__["_REFUSAL_STATUS"]
    raise AssertionError("no module of the servicer's assembly holds `_refuse` — the gate is blind")


MARKERS = frozenset(marker for marker, _ in _raiser_table())
DOMAINS = {"knowledge": knowledge, "conventions": conventions}
RAISERS = {"_refuse", "_refuse_absent"}


def _tree(module: object) -> ast.Module:
    # The knowledge domain is a family of modules (RF-2.6): its refusals are judged wherever
    # they moved, not in the one file the gate was written against.
    if module is knowledge:
        return knowledge_tree()
    return ast.parse(Path(inspect.getsourcefile(module)).read_text())  # type: ignore[arg-type]


def _refusal_dicts(node: ast.AST) -> list[ast.Dict]:
    """The dict literals a `return` hands back with an ``error`` key — alone or inside a tuple."""
    found: list[ast.Dict] = []
    for ret in ast.walk(node):
        if not isinstance(ret, ast.Return) or ret.value is None:
            continue
        values = ret.value.elts if isinstance(ret.value, ast.Tuple) else [ret.value]
        for value in values:
            if isinstance(value, ast.Dict) and any(
                isinstance(k, ast.Constant) and k.value == "error" for k in value.keys
            ):
                found.append(value)
    return found


def _keys(literal: ast.Dict) -> set[str]:
    return {k.value for k in literal.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}


def _functions(tree: ast.Module) -> dict[str, ast.AsyncFunctionDef | ast.FunctionDef]:
    return {
        node.name: node for node in tree.body if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
    }


def _called_name(node: ast.AST) -> str:
    call = node.value if isinstance(node, ast.Await) else node
    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
        return call.func.id
    return ""


def _may_refuse(tree: ast.Module) -> dict[str, set[str]]:
    """function name -> the markers its refusals carry, to a fixpoint over pass-through returns."""
    functions = _functions(tree)
    markers: dict[str, set[str]] = {}
    for name, fn in functions.items():
        dicts = _refusal_dicts(fn)
        if dicts:
            markers[name] = set().union(*(_keys(d) & MARKERS for d in dicts))
    changed = True
    while changed:
        changed = False
        for name, fn in functions.items():
            given: dict[str, str] = {}
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    given[node.targets[0].id] = _called_name(node.value)
            for node in ast.walk(fn):
                if isinstance(node, ast.Return) and isinstance(node.value, ast.Name):
                    source = given.get(node.value.id, "")
                    if source in markers:
                        before = markers.get(name)
                        merged = (before or set()) | markers[source]
                        if before != merged:
                            markers[name] = merged
                            changed = True
    return markers


def test_every_refusal_carries_a_marker_the_servicer_maps() -> None:
    unmarked = []
    for label, module in DOMAINS.items():
        for name, fn in _functions(_tree(module)).items():
            for literal in _refusal_dicts(fn):
                if not _keys(literal) & MARKERS:
                    unmarked.append(f"{label}.{name}:{literal.lineno}")
    assert not unmarked, (
        "these domain refusals carry no marker, so no servicer can say who fixes them — add one of "
        f"{sorted(MARKERS)}: {unmarked}"
    )


def _domain_aliases(module: object, family: tuple[object, ...]) -> dict[str, str]:
    """`{name: label}` for each name the module binds to a domain module: `knowledge_entries` → knowledge."""
    found: dict[str, str] = {}
    for name, value in vars(module).items():
        if any(value is member for member in family):
            found[name] = "knowledge"
        elif value is conventions:
            found[name] = "conventions"
    return found


def test_every_servicer_method_that_can_receive_a_refusal_raises_it() -> None:
    refusing = {label: _may_refuse(_tree(module)) for label, module in DOMAINS.items()}
    assert refusing["knowledge"], "the derivation found no refusing knowledge function — the instrument is blind"

    assembly = {c.__name__ for c in (GraphServiceImpl, *first_party_bases(GraphServiceImpl))}
    # A call is judged by what its name is BOUND to in the servicer's module, not by the name:
    # the knowledge domain is a family of modules (RF-2.6), imported as `knowledge_entries` and the like.
    family = knowledge_modules()
    methods = [
        (method, _domain_aliases(module, family))
        for module in assembly_modules(GraphServiceImpl)
        for cls in _tree(module).body
        if isinstance(cls, ast.ClassDef) and cls.name in assembly
        for method in cls.body
        if isinstance(method, ast.AsyncFunctionDef)
    ]
    silent = []
    checked = 0
    for method, aliases in methods:
        calls = [
            (aliases[node.func.value.id], node.func.attr)
            for node in ast.walk(method)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id in aliases
            and node.func.attr in refusing[aliases[node.func.value.id]]
        ]
        if not calls:
            continue
        checked += 1
        names = {n.func.id for n in ast.walk(method) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        if names & RAISERS:
            continue
        read = {n.value for n in ast.walk(method) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        for label, fn in calls:
            missing = refusing[label][fn] - read
            if missing:
                silent.append(f"{method.name} <- {label}.{fn} (unread: {sorted(missing)})")
    assert checked >= 10, f"only {checked} servicer methods receive a refusal — the derivation lost its population"
    assert not silent, (
        "these servicer methods hand a domain refusal back as status OK — pass the result through "
        f"`_refuse` before any audit row: {silent}"
    )
