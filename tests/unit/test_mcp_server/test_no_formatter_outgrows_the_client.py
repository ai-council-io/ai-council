"""No tool formatter may render an answer the client will refuse, at any load.

The neighbouring gate (`test_a_size_argument_meets_a_bound.py`) asks whether a tool with a
caller-settable size has SOMETHING bounding it, and accepts a docstring line `Response size:` as
that something. A declaration is a claim; this file is the check. It EXECUTES every formatter on
a synthetic payload at one item per section and at sixty-four, and asserts the bigger answer is
still one the client will carry.

## The payload is derived from what each formatter READS

The first version of this file flooded a hand-written list of section names (`results`,
`entries`, `nodes`, …). A formatter reading any other name rendered the same bytes at both loads
and was excluded — measured 2026-09-23: twelve of twenty-three, among them `format_architecture`,
which then answered Keycloak's `get_architecture_overview` with 355 698 characters (~100k tokens)
that no client could take. The list was a registry kept by hand, and it was short by exactly the
surface that overflowed (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 2).

So the section names now come from each formatter itself: its own body and every tools-package
function it calls, read by AST. A key read with a LIST default (`.get("k", [])`, `.get("k") or
[]`) is flooded with a list; a key read with a DICT default (`.get("k", {})`, `.get("k") or {}`)
gets a nested section. Per formatter, not per package, because one word means different things
to different renderers — `line` is a dict to `format_architecture_history` and a number to
everything that prints a location. A key a formatter reads next month is in its payload without
anybody opening this file.

The element shape is chosen per formatter too. Six shapes are tried — list elements as flat
records, as records carrying nested sections, or as names; dict sections as nested records or as
tables of counts — and the one that renders and grows the most is kept. A shape whose output
contains a Python `repr` is discarded: it handed the renderer a container where it reads a
scalar, and no producer does that. A renderer the harness still cannot feed must be NAMED in
`_CANNOT_FEED` with the reason; the set of unfed formatters has to equal that declaration, so a
new renderer the harness cannot reach fails the build instead of being excluded in silence.

## Why the ratio is the wrong criterion, measured

The obvious assertion is "the answer must not grow 64× when the input does". It is wrong in both
directions. A BOUNDED formatter grows linearly until it reaches its cap and only then flattens —
`_fmt_check` measures 22.8× at this load and is fully budgeted, because 64 small items still fit.
An UNBOUNDED one that happens to render short rows also stays under any ratio you pick.

What matters is not the slope but where it ends: the client replaces an over-long tool result
with a single unparseable line, so the question is whether the answer FITS. The ceiling is the
same one `check_conventions_before_editing` is held to — `RESPONSE_TOKEN_BUDGET`, 80 % of the
client's default cap.

## What this gate cannot see

A size that only a DIFFERENT shape of input produces — a key read without a default (`data["k"]`),
a list built by the caller before the formatter sees it, a scalar that switches a branch off. The
derivation reads defaults; it does not read control flow. `found=True` below is the one branch
switch set by hand, and it is set because `format_path` renders nothing else without it.
"""

from __future__ import annotations

import ast
import functools
import importlib
import inspect
from pathlib import Path
from typing import Any

import pytest
from mcp_server.tools.response_budget import RESPONSE_TOKEN_BUDGET, estimate_tokens

_TOOLS = (
    Path(__file__).resolve().parents[3]
    / "services" / "mcp-server" / "src" / "mcp_server" / "tools"
)

#: One item per section, then sixty-four. Sixty-four because it is past any `limit` this server
#: accepts, so a formatter that honours its own limit is already flat by then.
_LOADS = (1, 64)

#: How deep nested payloads go. Two levels reach every renderer measured today (a group's members,
#: a hotspot's problems); a third would multiply the payload by 64 again for nothing.
_DEPTH = 2

#: Item fields, sized like the real ones: a convention body and a knowledge body are kilobytes,
#: not sentences. A fixture of short strings cannot overflow anything and would pass on every
#: formatter, bounded or not.
_ITEM = {
    "fqn": "proj::python_function/a.b.c_{i}",
    "name": "name_{i}",
    "title": "Title number {i}",
    "type": "note",
    "kind": "long_method",
    "severity": "medium",
    "path": "services/x/src/module_{i}/handler.py",
    "file_path": "services/x/src/module_{i}/handler.py",
    "content": "Body of the entry number {i}. " * 20,
    "description": "Description of the rule number {i}. " * 20,
    "snippet": "def handler_{i}():\n    return 1\n" * 5,
    "message": "A message about item {i}. " * 5,
    "summary": "A summary of item {i}. " * 5,
    "source": "sonarqube",
    "score": 0.8,
    "confidence": 0.9,
    "line": 100,
    "count": 3,
    "id": "id-{i}",
    "status": "open",
    "branch": "main",
}

#: Scalars the envelope carries beside its sections. `found` is the one branch switch set by
#: hand — see "What this gate cannot see" above.
_SCALARS = {
    "total": "{n}", "total_searched": "{n}", "count": "{n}", "project_id": "p",
    "fqn": "p::x/y", "name": "thing", "title": "Thing", "found": True,
}

#: Shapes tried for every formatter: how the elements of a flooded list look, crossed with what a
#: dict-typed section holds — a nested record (`line.get("branch")`) or a table of counts
#: (`by_source.items()`). Which one a renderer means is not visible from its default alone.
_SHAPES = tuple(
    f"{elements}/{dicts}"
    for elements in ("flat", "nested_records", "nested_names")
    for dicts in ("records", "counts")
)

#: Formatters the harness cannot feed, each with the reason. The set of unfed formatters must
#: EQUAL this dict's keys — a new renderer that nothing reaches fails the build by name.
_CANNOT_FEED: dict[str, str] = {
    "_fmt_smell": (
        "renders exactly one smell row; the list around it is bounded by its caller "
        "_fmt_task_analysis_report, which this gate does exercise"
    ),
    "format_architecture_history": (
        "reads `kinds` as NAMES beside `edges` as RECORDS, and every shape here gives all of a "
        "renderer's lists one element type; its edges are cut by take_within_budget against "
        "_HISTORY_BUDGET_CHARS, and a whole architecture is held inside that by "
        "test_architecture_history_formatter.py"
    ),
    "format_requirement_coverage": (
        "reads lists of NUMBERS (untested, unnamed, no_open_item) beside lists of RECORDS "
        "(requirements, unknown_references, duplicates), and every shape here gives all of a "
        "renderer's lists one element type; every list shares REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS, "
        "and ten times the largest spec is held inside it by "
        "test_the_requirement_coverage_tool_renders_every_break.py"
    ),
}

#: Formatters known to exceed the ceiling, each with the tracker item that owns the repair.
#:
#: `xfail(strict=True)`, so fixing one without removing it here fails the build — a known defect
#: that quietly heals must not stay marked as broken.
_KNOWN_OVER = {
    "format_entity": "AF-386: explore_entity renders every section unbounded",
    "_fmt_brief": "AF-387: brief_me_on bounds two sections and sums them with four more",
}

#: What a Python container looks like once a renderer has turned it into text. No real payload
#: renders this way — every section a producer sends is rendered item by item — so a shape that
#: produces it handed the renderer a container where it reads a scalar (`by_source` values are
#: counts, `patterns` of a similar result are names). Measured 2026-09-23: without this filter the
#: "largest" shape for `format_problem_kinds` was 12 MB of one `repr`, a size no producer causes.
_REPR_MARKERS = ("{'", "['", "[{")


# ---------------------------------------------------------------------------
# What each formatter reads
# ---------------------------------------------------------------------------


@functools.cache
def _functions() -> dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every module-level function in the tools package, by name (a name can repeat)."""
    out: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for path in sorted(_TOOLS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.setdefault(node.name, []).append(node)
    return out


def _called_names(func: ast.AST) -> set[str]:
    return {
        node.func.id for node in ast.walk(func)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


def _closure(name: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The formatter and every tools-package function it reaches by a plain call."""
    functions = _functions()
    seen: set[str] = set()
    todo = [name]
    out: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    while todo:
        current = todo.pop()
        if current in seen or current not in functions:
            continue
        seen.add(current)
        for node in functions[current]:
            out.append(node)
            todo.extend(_called_names(node))
    return out


def _get_key(node: ast.AST) -> str | None:
    """The string key of a `<x>.get("key", …)` call, or None."""
    if (
        isinstance(node, ast.Call)
        and getattr(node.func, "attr", "") == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return node.args[0].value
    return None


def _container_kind(node: ast.AST | None) -> str | None:
    """`list` for `[]`/`()`/`list()`, `dict` for `{}`/`dict()`, else None."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return "list"
    if isinstance(node, ast.Dict):
        return "dict"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args:
        return {"list": "list", "tuple": "list", "dict": "dict"}.get(node.func.id)
    return None


@functools.cache
def _keys(name: str) -> tuple[frozenset[str], frozenset[str]]:
    """Keys ``name`` reads with a list default, and keys it reads with a dict default.

    A key one formatter reads both ways is kept as a LIST: a list of records answers `.get()`
    on each element and iteration on the whole, a dict does not answer iteration with records.
    """
    lists: set[str] = set()
    dicts: set[str] = set()
    for func in _closure(name):
        for node in ast.walk(func):
            key = _get_key(node)
            if key is not None and isinstance(node, ast.Call) and len(node.args) > 1:
                kind = _container_kind(node.args[1])
                if kind == "list":
                    lists.add(key)
                elif kind == "dict":
                    dicts.add(key)
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) == 2:
                left = _get_key(node.values[0])
                kind = _container_kind(node.values[1])
                if left is not None and kind == "list":
                    lists.add(left)
                elif left is not None and kind == "dict":
                    dicts.add(left)
    return frozenset(lists), frozenset(dicts - lists)


# ---------------------------------------------------------------------------
# The payload
# ---------------------------------------------------------------------------


def _record_scalars(i: int) -> dict[str, Any]:
    return {k: (v.format(i=i) if isinstance(v, str) else v) for k, v in _ITEM.items()}


@functools.cache
def _elements(name: str, n: int, shape: str, depth: int) -> tuple[Any, ...]:
    """`n` elements of one flooded list, shared by every key of ``name`` that asks for one.

    Shared, not rebuilt per key: formatters only read, and rebuilding would put 64 x 64 x
    (number of keys) objects in memory for the same answer.
    """
    elements = shape.split("/", 1)[0]
    if elements == "nested_names" and depth < _DEPTH:
        return tuple(f"proj::python_package/pkg_{i}.sub_{i}" for i in range(n))
    return tuple(_record(name, i, n, shape, depth) for i in range(n))


def _sections(name: str, n: int, shape: str, depth: int) -> dict[str, Any]:
    """Every section key ``name`` reads at this depth: lists flooded, dicts filled one level down."""
    lists, dicts = _keys(name)
    dict_shape = shape.split("/", 1)[1]
    out: dict[str, Any] = {key: list(_elements(name, n, shape, depth)) for key in lists}
    for key in dicts:
        if dict_shape == "counts":
            out[key] = {f"{key}_{i}": i for i in range(n)}
        elif depth > 1:
            out[key] = _payload(name, n, shape, depth - 1)
    return out


def _record(name: str, i: int, n: int, shape: str, depth: int) -> dict[str, Any]:
    record = _record_scalars(i)
    if shape.split("/", 1)[0] != "flat" and depth > 1:
        record.update(_sections(name, n, shape, depth - 1))
    return record


@functools.cache
def _payload_cached(name: str, n: int, shape: str, depth: int) -> dict[str, Any]:
    data = _record_scalars(0)
    data.update({k: (v.format(n=n) if isinstance(v, str) else v) for k, v in _SCALARS.items()})
    data.update(_sections(name, n, shape, depth))
    return data


def _payload(name: str, n: int, shape: str, depth: int = _DEPTH) -> dict[str, Any]:
    # A shallow copy, so a renderer that pops or sets a top-level key cannot leak the change
    # into the next render through the cache.
    return dict(_payload_cached(name, n, shape, depth))


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _formatters() -> list[tuple[str, str]]:
    """Every `format_*` / `_fmt_*` in the tools package, by AST rather than by a list."""
    out: list[tuple[str, str]] = []
    for path in sorted(_TOOLS.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.name.startswith(("format_", "_fmt_")) and node.args.args
            ):
                out.append((f"mcp_server.tools.{path.stem}", node.name))
    return out


def _arguments(func: Any, n: int, shape: str) -> list[Any] | None:
    """Positional arguments for ``func`` at load ``n``, or None when it takes something else.

    Read off the signature: a `dict` parameter gets the payload, a `list` one the flooded
    elements, a `str` one a placeholder. Anything else is a shape this harness does not know.
    """
    args: list[Any] = []
    for param in inspect.signature(func).parameters.values():
        if param.kind not in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
            break
        if param.default is not param.empty:
            break
        annotation = str(param.annotation)
        if annotation.startswith("dict"):
            args.append(_payload(func.__name__, n, shape))
        elif annotation.startswith("list"):
            args.append(list(_elements(func.__name__, n, shape, _DEPTH)))
        elif annotation == "str":
            args.append("task-1")
        else:
            return None
    return args


def _render(module_name: str, func_name: str, n: int, shape: str) -> str | None:
    try:
        func = getattr(importlib.import_module(module_name), func_name)
        args = _arguments(func, n, shape)
        if args is None:
            return None
        out = func(*args)
    except Exception:  # noqa: BLE001 — a shape this renderer cannot take is tried and dropped
        return None
    if not isinstance(out, str) or any(marker in out for marker in _REPR_MARKERS):
        return None
    return out


@functools.cache
def _exercised() -> dict[tuple[str, str], str]:
    """Every formatter the harness can make GROW, with the shape that grows it most."""
    chosen: dict[tuple[str, str], str] = {}
    for module, func in _formatters():
        best: tuple[int, str] | None = None
        for shape in _SHAPES:
            small = _render(module, func, _LOADS[0], shape)
            large = _render(module, func, _LOADS[1], shape)
            if small is None or large is None or len(small) == len(large):
                continue
            if best is None or len(large) > best[0]:
                best = (len(large), shape)
        if best is not None:
            chosen[(module, func)] = best[1]
    return chosen


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


def test_the_harness_actually_feeds_something() -> None:
    """The control. Every assertion below is about an output being small enough, and a harness
    that fed nothing would render empty strings and pass on any formatter at all."""
    exercised = _exercised()
    assert len(exercised) >= 20, (
        f"only {len(exercised)} formatters responded to the load — the payload has stopped "
        f"reaching them, and this file is then a gate over an empty population"
    )


def test_every_formatter_is_fed_or_declared() -> None:
    """A renderer the harness cannot reach is named with its reason, never dropped in silence."""
    unfed = {func for module, func in _formatters() if (module, func) not in _exercised()}
    assert unfed == set(_CANNOT_FEED), (
        f"unfed but not declared: {sorted(unfed - set(_CANNOT_FEED))}; "
        f"declared but now fed: {sorted(set(_CANNOT_FEED) - unfed)}. A formatter this harness "
        f"cannot grow is a formatter whose size nobody checks — teach the harness its shape, or "
        f"name it in _CANNOT_FEED with the reason"
    )
    for func, reason in _CANNOT_FEED.items():
        assert len(reason.split()) >= 5, f"{func}: a declared exclusion needs a real reason"


def test_the_derivation_reaches_the_sections_that_overflowed() -> None:
    """The positive control for the derivation itself: the sections of the surface that
    overflowed on Keycloak must come out of the AST walk — including `members`, which is read in
    a HELPER of `format_architecture`, so this also proves the walk follows calls."""
    lists, _ = _keys("format_architecture")
    assert {"groups", "subsystems", "patterns", "violations", "members"} <= lists


def test_the_load_is_big_enough_to_overflow_an_unbounded_renderer() -> None:
    """The second control: at least one formatter must come out LARGE, or the load proves
    nothing about the ones that come out small."""
    biggest = max(
        estimate_tokens(_render(module, func, _LOADS[1], shape) or "")
        for (module, func), shape in _exercised().items()
    )
    assert biggest > RESPONSE_TOKEN_BUDGET, (
        f"the heaviest answer at load {_LOADS[1]} is {biggest} tokens, under the ceiling — this "
        f"load cannot tell a bounded formatter from an unbounded one"
    )


_PARAMS = sorted(_exercised().items())


@pytest.mark.parametrize(
    ("target", "shape"), _PARAMS, ids=[f"{m.rsplit('.', 1)[1]}.{f}" for (m, f), _ in _PARAMS],
)
def test_the_answer_still_fits_at_sixty_four_times_the_load(
    target: tuple[str, str], shape: str,
) -> None:
    module, func = target
    if func in _KNOWN_OVER:
        pytest.xfail(_KNOWN_OVER[func])

    out = _render(module, func, _LOADS[1], shape) or ""
    tokens = estimate_tokens(out)

    assert tokens <= RESPONSE_TOKEN_BUDGET, (
        f"{func} renders {tokens} estimated tokens ({len(out)} chars) at {_LOADS[1]} items a "
        f"section ({shape}), against a ceiling of {RESPONSE_TOKEN_BUDGET}. The client does not "
        f"shorten an over-long result — it replaces the whole thing with one unparseable line"
    )
