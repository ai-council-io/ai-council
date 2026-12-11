"""A size budget may shorten a page; it may never shorten one quietly (AF-14).

## The class of defect

`take_within_budget` returns `(taken, omitted)`. The second half is the whole
difference between a page and a wrong fact: a response that simply ends looks
complete, and a caller who believes they saw everything stops looking. Every surface
in this package already knows that — `format_search` puts `budget_omitted` in its
header, `format_code_search` counts whole files, `list_conventions` says "page ended
on: response size budget", `format_architecture_history` writes `<truncated>` and
names the cheaper question.

Which is exactly why the next one will not. `curate_knowledge`'s cluster trim (the
tool went with the curator, KC-2.21; the lesson did not) WAS announced and its test
could not fail; the orphan axis beside it dropped rows with no marker at all, because
the reader counted what the WINDOW left and not what the budget took. The mistake is
never "I decided not to say" — it is "I did not notice this could be short".

## Why the registry is the code

The list of call sites is read out of the source with `ast`, so a surface added
tomorrow is under this gate without anyone remembering the file exists. A test that
enumerated the surfaces it knew about would be written by the same person who forgot
the orphan axis, and would forget it identically.

What is checked is deliberately narrow: the count of omitted items must be BOUND to a
real name and READ again in the same function. That is a shape, not a proof that the
sentence it produces is honest — the honest-sentence tests live next to each surface
(`test_search_response_budget.py`, `test_list_conventions_pagination.py`). This one catches the case those cannot: a
brand-new call site nobody wrote a test for.
"""

from __future__ import annotations

import ast
from pathlib import Path

import mcp_server.tools as tools_pkg

TOOLS_DIR = Path(tools_pkg.__file__).parent
BUDGET_MODULE = TOOLS_DIR / "response_budget.py"


def _budget_functions() -> frozenset[str]:
    """Every primitive in `response_budget` that returns `(taken, omitted)`, read off its annotation.

    Derived rather than listed: `take_within_share` joined `take_within_budget` on 2026-09-23, and a
    gate that named only the first would have guarded half the page-cutting in this package — the
    very shape of defect it exists to catch.
    """
    tree = ast.parse(BUDGET_MODULE.read_text(encoding="utf-8"))
    return frozenset(
        node.name for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.returns is not None
        and ast.unparse(node.returns).replace(" ", "").startswith("tuple[list[")
        and ast.unparse(node.returns).replace(" ", "").endswith(",int]")
    )


BUDGET_FNS = _budget_functions()


class _CallSite:
    def __init__(self, path: Path, func: str, node: ast.Assign, called: str) -> None:
        self.path = path
        self.func = func
        self.node = node
        self.called = called

    @property
    def where(self) -> str:
        return f"{self.path.name}:{self.node.lineno} in {self.func}()"


def _called_name(call: ast.Call) -> str:
    called = call.func
    return called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")


def _tool_modules() -> list[Path]:
    """The modules that USE the primitives; the module defining them composes them by design."""
    return [path for path in sorted(TOOLS_DIR.glob("*.py")) if path != BUDGET_MODULE]


def _call_sites() -> list[_CallSite]:
    """Every `x, y = <budget primitive>(...)` under `mcp_server/tools`, from source."""
    sites: list[_CallSite] = []
    for path in _tool_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(func):
                if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
                    continue
                called = _called_name(node.value)
                if called in BUDGET_FNS:
                    sites.append(_CallSite(path, func.name, node, called))
    return sites


def _unassigned_calls() -> list[str]:
    """Budget calls whose result is not assigned where they are made — returned, passed on, dropped.

    Such a call hands `(taken, omitted)` to code this gate cannot follow: a helper that does
    `return take_within_budget(...)` makes every one of ITS callers invisible here. Measured
    2026-09-23: `formatters._take_rows` was exactly that, and the four sites calling it were outside
    every check in this file.
    """
    found: list[str] = []
    for path in _tool_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assigned = {
            id(node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
        }
        found.extend(
            f"{path.name}:{node.lineno} {_called_name(node)}(...)"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _called_name(node) in BUDGET_FNS
            and id(node) not in assigned
        )
    return found


def _reads_of(func_node: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> int:
    return sum(
        1 for n in ast.walk(func_node)
        if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)
    )


def _enclosing(path: Path, func_name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == func_name:
            return node
    raise AssertionError(f"{func_name} vanished from {path}")


def test_the_scan_finds_the_call_sites_it_is_meant_to_guard() -> None:
    """The anti-vacuum guard.

    Without it the assertions below pass forever the moment the AST walk stops
    matching — a renamed import, a helper the call moves into — and a gate that
    silently guards nothing is worse than no gate, because it is counted as one.
    """
    assert {"take_within_budget", "take_within_share"} <= BUDGET_FNS, (
        f"the primitives were derived as {sorted(BUDGET_FNS)}; the annotation walk stopped "
        f"recognising a `(taken, omitted)` return"
    )
    sites = _call_sites()
    assert len(sites) >= 5, (
        f"the scan found {len(sites)} call sites of {sorted(BUDGET_FNS)}; it guarded six when "
        f"it was written, so either the surfaces went away or the walk stopped seeing them"
    )
    files = {site.path.name for site in sites}
    assert {"formatters.py", "conventions_tool.py", "enforcement.py"} <= files, files
    assert "take_within_share" in {site.called for site in sites}, (
        "no site calls take_within_share, so half of what this gate guards is untested by it"
    )


def test_no_budget_call_hides_behind_a_wrapper() -> None:
    """A trim is judged where its `(taken, omitted)` is bound — so it must be bound where it is made."""
    hidden = _unassigned_calls()
    assert not hidden, (
        f"these budget calls hand their pair on instead of binding it: {hidden}. Call the "
        f"primitive where the page is assembled, so the omission count is bound and read there"
    )


def test_every_budget_trim_binds_its_omission_count() -> None:
    """`_, kept = …` and `kept, _ = …` are how a trim becomes invisible."""
    anonymous = [
        site.where for site in _call_sites()
        if not (
            isinstance(site.node.targets[0], ast.Tuple)
            and len(site.node.targets[0].elts) == 2
            and isinstance(site.node.targets[0].elts[1], ast.Name)
            and site.node.targets[0].elts[1].id != "_"
        )
    ]
    assert not anonymous, (
        f"{sorted(BUDGET_FNS)} return (taken, omitted) and these sites discard the second "
        f"half: {anonymous}. A page that ends silently reads as a complete one."
    )


def test_every_omission_count_is_read_again_where_it_was_taken() -> None:
    """Bound but never read is the same page with a longer diff.

    Proven by mutation on the live tree (reverted): deleting the
    `if dropped_by_budget:` block from `_cluster_section` leaves the name bound and
    unread, and this test names that site.
    """
    unread = []
    for site in _call_sites():
        target = site.node.targets[0]
        assert isinstance(target, ast.Tuple)  # guarded by the test above
        omitted = target.elts[1]
        assert isinstance(omitted, ast.Name)
        func_node = _enclosing(site.path, site.func)
        if _reads_of(func_node, omitted.id) == 0:
            unread.append(f"{site.where} binds `{omitted.id}` and never reads it")
    assert not unread, (
        "these surfaces compute how much they dropped and then drop that too: "
        + "; ".join(unread)
    )
