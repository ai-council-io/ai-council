"""A tool whose answer the caller sizes must have something bounding that answer.

Audit AF-107. `share_budget`/`take_within_budget` existed and were applied to
four surfaces. **How many surfaces take a size argument had never been counted**
— which is exactly how the AF-14 defect lived: a mechanism exists, reaches part
of the population, and nobody asks which part.

Counting it found one surface of fourteen with no bound at all
(`get_dependency_graph`: `depth` reaches 5, and `format_graph` rendered whatever
the traversal returned). Every other one caps its ROW — a snippet at 400
characters, a body read through a window — so `limit × row` is finite.

## The population is derived from the MCP registry

Every `@mcp.tool()` with an `int` parameter. `int` is the honest proxy for "the
caller sets the size": `limit`, `offset`, `depth`, `snippet_lines`,
`max_matches_per_file` are all of them, and a name list would miss the next one.

## Two ways to satisfy it

1. **Call the budget** — directly, or through a formatter that does.
2. **Declare the bound** — a docstring line `Response size:` saying what makes
   the answer finite. That is the honest answer for a tool whose rows are capped
   individually: a byte budget on top would be a second mechanism for a job
   already done, and the next reader deserves to know which one is load-bearing.

A tool with neither is the AF-107 defect itself: a caller-settable size with
nothing on the other end.

## How the call walk resolves a name

A function is read from its own module, and a bare call inside it is resolved the
way Python would: the name defined in that module, else the name the module
imports from another tool module. That matters because names collide: a method
`render` in one module and a different `render` in another are not the same
function, and counting by text made the walk take 104 of 482 functions — its own
"implausible" bound caught it. Calls through an attribute (`x.format_y(`) are
never counted: that is another object's method sharing a name.

## What it does not see

**A size the PROJECT sets.** The population is "a caller-settable size", so a tool with no
`int` argument is outside it however large its answer: `get_architecture_overview` rendered
355 698 characters on Keycloak (2026-09-23) and was never in this list. Answer size as such is
held by `test_no_formatter_outgrows_the_client.py`, which EXECUTES every formatter on a grown
payload.

**Whether a declaration is true.** `Response size:` is text. Two of them were false on
2026-09-23 — `get_riskiest_problems` said a problem row "carries no free text" (each prints its
message), `find_similar_implementations` counted its snippets and not its knowledge blocks — and
both passed here. `test_ranked_answers_fit_the_client.py` now executes both.
"""

from __future__ import annotations

import ast
import re
import textwrap
from functools import cache
from pathlib import Path

import pytest

_TOOLS_DIR = (
    Path(__file__).resolve().parents[3]
    / "services" / "mcp-server" / "src" / "mcp_server" / "tools"
)
_BUDGET_CALL = re.compile(r"take_within_budget|take_within_share|share_budget")
_DECLARES = re.compile(r"^\s*Response size:", re.MULTILINE)


@cache
def _modules() -> dict[str, dict[str, str]]:
    """``module -> {function: source}`` of every tool module, bar the budget primitives'."""
    modules: dict[str, dict[str, str]] = {}
    for path in sorted(_TOOLS_DIR.glob("*.py")):
        if path.name == "response_budget.py":
            continue
        source = path.read_text()
        lines = source.splitlines()
        modules[path.stem] = {
            node.name: "\n".join(lines[node.lineno - 1 : node.end_lineno])
            for node in ast.walk(ast.parse(source))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
    return modules


@cache
def _imports() -> dict[str, dict[str, str]]:
    """``module -> {local name: tool module it came from}``, from ``from .x import y``.

    Only a name imported into the module can be called bare; an attribute call is another
    object's method, and ``import x`` is not how these modules take each other.
    """
    found: dict[str, dict[str, str]] = {}
    for path in sorted(_TOOLS_DIR.glob("*.py")):
        if path.name == "response_budget.py":
            continue
        mapping: dict[str, str] = {}
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                origin = node.module.split(".")[-1]
                for alias in node.names:
                    mapping[alias.asname or alias.name] = origin
        found[path.stem] = mapping
    return found


def _calls(source: str) -> set[str]:
    """Names called BARE in this function — `format_x(` yes, `x.format_x(` no, text in a docstring no.

    Read from the parsed call nodes: a docstring or a comment naming a function is not a call,
    and counting it told the walk a function spends a budget it never touches.
    """
    return {
        node.func.id
        for node in ast.walk(ast.parse(textwrap.dedent(source)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


def _resolve(module: str, name: str) -> tuple[str, str] | None:
    """Where a bare name called in ``module`` is defined: its own module first, then its import."""
    if name in _modules().get(module, {}):
        return module, name
    origin = _imports().get(module, {}).get(name)
    if origin and name in _modules().get(origin, {}):
        return origin, name
    return None


def _budgeted_formatters() -> set[tuple[str, str]]:
    """Functions that spend the budget themselves, so the tools calling them inherit it.

    Read from EVERY tool module. Until 2026-09-23 only `formatters.py` was read, so
    `enforcement._fmt_similar` was invisible here and its tool passed on a declared bound alone.

    Closed over calls: a formatter that delegates to one that spends the budget spends it too, and
    the name is resolved to the module that defines or exports it. Until 2026-09-29 only a DIRECT
    call counted, so `format_code_search` — which since ADR-182 hands every answer to
    `_format_code_search` — read as unbounded and failed `grep_code`. Reading the text instead of
    the calls made the walk take 104 of 482 functions on 2026-12-11 (a bare `render`, a docstring
    naming a formatter), which its own implausible-count assertion caught.
    """
    modules = _modules()
    budgeted = {
        (module, name)
        for module, functions in modules.items()
        for name, source in functions.items()
        if _BUDGET_CALL.search(source)
    }
    while True:
        grown = {
            (module, name)
            for module, functions in modules.items()
            for name, source in functions.items()
            if (module, name) not in budgeted
            and any(_resolve(module, call) in budgeted for call in _calls(source))
        }
        if not grown:
            return budgeted
        budgeted |= grown


class _Tool:
    def __init__(self, module: str, name: str, ints: list[str], body: str, doc: str) -> None:
        self.module, self.name, self.ints, self.body, self.doc = module, name, ints, body, doc

    def bounded(self, budgeted: set[tuple[str, str]]) -> bool:
        if _BUDGET_CALL.search(self.body):
            return True
        return any(_resolve(self.module, call) in budgeted for call in _calls(self.body))

    def declares(self) -> bool:
        return bool(_DECLARES.search(self.doc))

    def __repr__(self) -> str:
        return f"{self.name}({', '.join(self.ints)})"


def _sizeable_tools() -> list[_Tool]:
    found: list[_Tool] = []
    for path in sorted(_TOOLS_DIR.glob("*.py")):
        source = path.read_text()
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not any(
                isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool"
                for d in node.decorator_list
            ):
                continue
            ints = [
                a.arg
                for a in node.args.args + node.args.kwonlyargs
                if a.annotation is not None and ast.unparse(a.annotation) == "int"
            ]
            if ints:
                found.append(_Tool(
                    path.stem, node.name, ints,
                    "\n".join(lines[node.lineno - 1 : node.end_lineno]),
                    ast.get_docstring(node) or "",
                ))
    return found


@pytest.fixture(scope="module")
def tools() -> list[_Tool]:
    found = _sizeable_tools()
    # A walk that finds nothing passes everything below. The floor sits under the
    # count measured when this was written (14), not at it.
    assert len(found) >= 10, (
        f"only {len(found)} tools take a size argument — the walk is broken, not the code"
    )
    return found


class TestNothingIsSizedByTheCallerAlone:
    def test_every_size_argument_meets_a_budget_or_a_declared_bound(
        self, tools: list[_Tool],
    ) -> None:
        budgeted = _budgeted_formatters()
        unbounded = [t for t in tools if not t.bounded(budgeted) and not t.declares()]
        assert not unbounded, (
            f"{unbounded} let the caller set the size of an answer that nothing bounds. "
            f"Either spend the response budget, or add a docstring line starting "
            f"'Response size:' naming what makes the answer finite"
        )

    def test_both_ways_are_in_use(self, tools: list[_Tool]) -> None:
        """The control: with every tool on one branch, deleting the other passes."""
        budgeted = _budgeted_formatters()
        assert [t for t in tools if t.bounded(budgeted)], "no tool spends the budget"
        assert [t for t in tools if t.declares()], "no tool declares its bound"

    def test_a_declared_bound_names_what_bounds_it(self, tools: list[_Tool]) -> None:
        """'Response size:' with nothing after it satisfies a regex and no reader."""
        for tool in tools:
            for line in tool.doc.splitlines():
                if line.strip().startswith("Response size:"):
                    said = line.split("Response size:", 1)[1].strip()
                    assert len(said) >= 20, f"{tool.name}: 'Response size:' names nothing"

    def test_the_graph_budget_actually_bites(self) -> None:
        """The gate above reads the SOURCE; this reads the OUTPUT.

        `_budgeted_formatters` reads the calls a function makes, so a call that is present and
        inert would satisfy it — a weakness demonstrated by a mutation that shadowed the call
        with `(10**9, 10**9) or share_budget(...)` and passed. Source cannot tell a spent budget
        from a mentioned one.

        `format_graph` is where that matters, because it is the surface AF-107
        found unbounded, so its budget is checked by executing it on an input no
        real project has yet: 4000 nodes and 3999 edges.
        """
        from mcp_server.tools.formatters import format_graph
        from mcp_server.tools.response_budget import GRAPH_RESPONSE_BUDGET_CHARS

        huge = {
            "nodes": [
                {"fqn": f"p::pkg{i}", "node_type": "Package", "name": f"pkg{i}"}
                for i in range(4000)
            ],
            "edges": [
                {"source": f"p::pkg{i}", "target": f"p::pkg{i + 1}",
                 "edge_type": "DEPENDS_ON"}
                for i in range(3999)
            ],
        }
        rendered = format_graph(huge)
        assert len(rendered) <= GRAPH_RESPONSE_BUDGET_CHARS + 2_000, (
            f"the graph rendered {len(rendered)} characters against a budget of "
            f"{GRAPH_RESPONSE_BUDGET_CHARS}"
        )
        # The counts keep telling the truth about the TRAVERSAL, and what was cut
        # is named — a page that simply ends reads as a complete small graph.
        assert 'count="4000"' in rendered and 'count="3999"' in rendered
        assert "budget_omitted" in rendered

    def test_a_graph_that_fits_is_rendered_whole(self) -> None:
        """The control: the budget must not trim what fits.

        Without this, a mutation that dropped everything would pass the test above
        — an empty page is comfortably under budget.
        """
        from mcp_server.tools.formatters import format_graph

        small = {
            "nodes": [{"fqn": "p::a", "node_type": "Package", "name": "a"}],
            "edges": [{"source": "p::a", "target": "p::b", "edge_type": "DEPENDS_ON"}],
        }
        rendered = format_graph(small)
        assert "budget_omitted" not in rendered
        assert "<node " in rendered and "<edge " in rendered

    def test_the_formatter_walk_actually_found_the_budgeted_ones(self) -> None:
        """Guards the half that fails silently.

        If `_budgeted_formatters` returned an empty set, every tool relying on a
        formatter would read as unbounded and the first assertion would fail
        loudly — but if it returned everything, they would all read as bounded
        and it would pass while checking nothing.
        """
        budgeted = _budgeted_formatters()
        names = {name for _, name in budgeted}
        assert {"format_graph", "format_architecture", "_fmt_similar"} <= names, (
            f"known budget spenders are missing from {sorted(names)} — the walk is broken"
        )
        everything = sum(len(functions) for functions in _modules().values())
        assert len(budgeted) * 5 < everything, (
            f"{len(budgeted)} of {everything} functions claim to spend the budget — "
            f"implausible, the walk is matching too much"
        )
