"""A function promising `list[str]` returns strings for BOTH spellings of one list.

## The class

Across this repository a recurring helper accepts "a list, or the JSON string Neo4j stored it
as" and promises `list[str]`. Two branches, one contract — and the JSON branch frequently
forgets to coerce, because `json.loads` returns whatever the JSON held:

    _parse_author_ids(["a", 1])   ->  ['a', 1]     ints
    _parse_author_ids('[1, 2]')   ->  [1, 2]       ints
    annotation                        list[str]

## Why this needs executing

Nothing else sees it. Measured by session 0d with a control:

    def narrowed_from_object(val: object) -> list[str]:
        if isinstance(val, list): return val       # pyright: silent
    def from_json_loads(val: str) -> list[str]:
        return json.loads(val)                     # pyright: silent
    def control(val: object) -> list[str]:
        return [1, 2]                              # pyright: ERROR — the control fires

`isinstance(val, list)` narrows `object` to `list[Unknown]`, which assigns to `list[str]`
legally; `json.loads` returns `Any`, which assigns to anything. A static sweep over the source
does not see it either — a sweep by `str(` in the body matched bodies where the call had
nothing to do with the coercing branch, and one by parameter shape matched `list[str] | None`
because the substring `str` is in it. Both instruments were run and both were wrong.

## The population is DISCOVERED, and by two apertures at once

A list of function names here would be the registry this project keeps banning — and would be
written by whoever forgot one. So the population is walked from the AST, and the two conditions
come from two independently-built sweeps that disagreed until they were intersected:

    shape (this session)   one parameter that admits BOTH a bare str and a list; returns list[str]
    intent  (session 0d)   the body calls json.loads

The shape filter alone sweeps in `parse_evidence_list`, whose contract is "list, comma-separated
string, or None" and which never claimed to parse JSON — probing it with `'[1, 2]'` tests an
input outside its contract. The intent filter alone sweeps in functions of other shapes. Only
the intersection asks the question that has an answer.

## The probes

`[1, 2]` alone is not enough (noted by session f2): a helper that coerces flat values passes it
and still lets `[{"x": 1}]` through, because `json.loads` yields any JSON and
`isinstance(parsed, list)` accepts a list of anything. Both are probed for exactly the reason
this project keeps writing down — a check must run on an input where the broken version answers
wrongly.
"""

from __future__ import annotations

import ast
import importlib
import json
import pathlib
from typing import Any

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
_SKIP_PARTS = (".venv", "node_modules", "__pycache__", "dist", "proto-gen")

#: Two spellings of one logical list, and two payload shapes. The second is the one a
#: flat-value coercion passes while still being wrong.
PROBES: tuple[tuple[str, list[Any]], ...] = (
    ("[1, 2]", [1, 2]),
    ('[{"x": 1}]', [{"x": 1}]),
)


def _admits_both_spellings(ann: ast.expr | None) -> bool:
    """A bare `str` AND a list — not a `str` nested inside `list[str]`."""
    if ann is None:
        return False
    if isinstance(ann, ast.Name) and ann.id in ("object", "Any"):
        return True
    if not isinstance(ann, ast.BinOp) or not isinstance(ann.op, ast.BitOr):
        return False
    members: list[ast.expr] = []

    def flatten(node: ast.expr) -> None:
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            flatten(node.left)
            flatten(node.right)
        else:
            members.append(node)

    flatten(ann)
    return any(
        isinstance(m, ast.Name) and m.id == "str" for m in members
    ) and any(
        isinstance(m, ast.Subscript) and isinstance(m.value, ast.Name)
        and m.value.id in ("list", "Sequence")
        for m in members
    )


def _returns_list_of_str(node: ast.FunctionDef) -> bool:
    ret = node.returns
    return (
        isinstance(ret, ast.Subscript)
        and isinstance(ret.value, ast.Name) and ret.value.id == "list"
        and isinstance(ret.slice, ast.Name) and ret.slice.id == "str"
    )


def _discover() -> list[tuple[str, str]]:
    """(module, function) for every helper that coerces either spelling into `list[str]`."""
    out: list[tuple[str, str]] = []
    for base in ("services", "packages"):
        for path in (ROOT / base).rglob("*.py"):
            if any(p in path.parts for p in _SKIP_PARTS) or "/src/" not in str(path):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:  # pragma: no cover - a broken file is another gate's problem
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef) or not _returns_list_of_str(node):
                    continue
                args = node.args
                if len(args.args) != 1 or args.vararg or args.kwonlyargs:
                    continue
                if not _admits_both_spellings(args.args[0].annotation):
                    continue
                if "json.loads" not in ast.unparse(node):
                    continue
                module = str(path).split("/src/", 1)[1].removesuffix(".py").replace("/", ".")
                out.append((module, node.name))
    return sorted(out)


def _discover_string_only() -> list[tuple[str, str]]:
    """The same class, for helpers that accept only the JSON spelling.

    Closes the blind spot session 0d named: `_parse_json_array_of_strings(raw: str)` belongs to
    this class and the sweep above cannot see it, because there is no second spelling to
    compare. The CONTRACT is still checkable — the equality assertion drops out, the "returns
    strings" one does not — so the gap is closed rather than declared.
    """
    out: list[tuple[str, str]] = []
    for base in ("services", "packages"):
        for path in (ROOT / base).rglob("*.py"):
            if any(p in path.parts for p in _SKIP_PARTS) or "/src/" not in str(path):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:  # pragma: no cover
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.FunctionDef) or not _returns_list_of_str(node):
                    continue
                args = node.args
                if len(args.args) != 1 or args.vararg or args.kwonlyargs:
                    continue
                ann = args.args[0].annotation
                if not (isinstance(ann, ast.Name) and ann.id == "str"):
                    continue
                if "json.loads" not in ast.unparse(node):
                    continue
                module = str(path).split("/src/", 1)[1].removesuffix(".py").replace("/", ".")
                out.append((module, node.name))
    return sorted(out)


COERCERS = _discover()
STRING_ONLY = _discover_string_only()


def test_the_sweep_found_the_population_at_all() -> None:
    """Without this, an AST walk that silently matched nothing would pass every test below."""
    assert len(COERCERS) >= 5, (
        "the walk found almost nothing, which means the discovery is broken rather than the "
        f"code being clean; got {COERCERS}"
    )


@pytest.mark.parametrize(("module", "name"), COERCERS, ids=[f"{m}.{n}" for m, n in COERCERS])
@pytest.mark.parametrize(("spelling", "value"), PROBES, ids=["ints", "objects"])
def test_both_spellings_of_one_list_give_the_same_strings(
    module: str, name: str, spelling: str, value: list[Any],
) -> None:
    fn = getattr(importlib.import_module(module), name)
    from_json, from_list = fn(spelling), fn(value)

    assert from_json == from_list, (
        f"{module}.{name} answers differently depending on how the SAME list was spelled: "
        f"{spelling!r} -> {from_json!r} but {value!r} -> {from_list!r}"
    )
    assert all(isinstance(item, str) for item in from_json), (
        f"{module}.{name} is annotated `-> list[str]` and returned {from_json!r}. "
        f"json.loads yields whatever the JSON held, and `isinstance(parsed, list)` accepts a "
        f"list of anything — nothing downstream re-checks, and pyright cannot see it."
    )


def test_the_probes_would_catch_a_broken_helper() -> None:
    """The control: a deliberately wrong helper must fail both assertions above."""
    def broken(val: object) -> list[str]:
        if isinstance(val, list):
            return [str(v) for v in val]
        return json.loads(str(val))

    for spelling, value in PROBES:
        assert broken(spelling) != broken(value) or not all(
            isinstance(x, str) for x in broken(spelling)
        ), f"the probe {spelling!r} does not distinguish a helper that skips coercion"


@pytest.mark.parametrize(
    ("module", "name"), STRING_ONLY, ids=[f"{m}.{n}" for m, n in STRING_ONLY],
)
@pytest.mark.parametrize(("spelling", "_value"), PROBES, ids=["ints", "objects"])
def test_a_string_only_helper_still_keeps_its_list_str_promise(
    module: str, name: str, spelling: str, _value: list[Any],
) -> None:
    """One spelling, so nothing to compare — but the annotation still promises strings.

    Named by session 0d as the sweep's blind spot: a helper of this class that accepts only the
    JSON string is invisible to the comparison above, and a broken one would pass unnoticed.
    Half the check survives without a second spelling, so it is applied rather than declared.
    """
    fn = getattr(importlib.import_module(module), name)
    result = fn(spelling)

    assert all(isinstance(item, str) for item in result), (
        f"{module}.{name} is annotated `-> list[str]` and returned {result!r} for {spelling!r}"
    )
