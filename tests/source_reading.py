"""Read a function's source from the file as it is NOW, not as it was at import time.

`inspect.getsource` resolves a function through `__code__.co_firstlineno` — a line number
frozen when the module was imported — and then reads the file's current contents. Edit the file
while a long test run is in flight, insert anything above the function, and the two disagree:
the reader gets whatever now occupies those lines.

Demonstrated on a scratch module, inserting three lines above `a`:

    before the edit   inspect.getsource(m.b)  ->  def b(): return 'MARKER_B'
    after  the edit   inspect.getsource(m.b)  ->  def a(): return 'MARKER_A'

No exception, no warning — a different function's body, silently.

This is not academic here. `tests/unit/test_mcp_server/test_branch_anchors.py` failed twice in
full-suite runs on 2026-08-24 and passed in isolation every time, and the difference was that
the long runs overlapped edits to `knowledge_tool.py`. The conclusion drawn from it — "the tree
has an order-dependent test" — was wrong, and reported to a person before it was checked.

**The failure is two-sided, and the quiet side is worse.** These assertions are gates: they check
that a call site still contains something. Reading the wrong function can just as easily make one
PASS — if the text it looks for happens to appear in whatever moved into those lines. A gate that
fails loudly is an annoyance; a gate that passes for the wrong reason is the thing gates exist to
prevent.

`ast` re-parses the file on every call, so the answer is always about the file on disk.

## How much of the suite still reads the unsafe way — count it before believing it is fixed

Measured 2026-08-24 by parsing the tests rather than grepping them, which took three tries to get
right:

    inspect.getsource calls, parsed from the AST              62
      argument is a MODULE — reads the whole file, no hazard  25
      argument is a function / class / attribute — HAZARDOUS  37
    of those, outside this helper and its own test            31   across 17 files

Two earlier figures were wrong in the same direction, both mine. **59** counted grep LINES rather
than calls. **70** counted regex hits including the words `inspect.getsource` inside docstrings —
this one among them. And neither split by argument: `getsource(some_module)` reads the whole file
and cannot land on the wrong function, so a quarter of the calls were never at risk.

The direction of the error is the one to notice: every correction made the hazard SMALLER, and
each intermediate number had already been sent to a peer.

**The silent direction is what makes the remaining 31 worth naming.** A gate that reads the wrong
function fails only when the string it looks for is absent from whatever body it got; when the
string is there, it is green and says nothing — the outcome gates exist to prevent.

ONE call site has been migrated: `test_branch_anchors.py::test_the_read_path_names_the_task`, the
one that actually bit. **Thirty remain.** That is a declared stopping point, not a completed job:
rewriting other authors' gates is churn with no measured benefit, and the deepest fix is not code
at all — do not edit source files while a suite is running. This paragraph exists so that finding
`source_of` in the tree cannot be read as "the problem was solved".

`inspect.getsourcefile` is a different function and carries no such hazard: it returns a path, not
a span. Two calls use it, and they need nothing.

"""
from __future__ import annotations

import ast
import inspect
import sys
import textwrap
from pathlib import Path
from typing import Any

_Def = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef

__all__ = ["attribute_names", "attributes_read", "source_of"]


def source_of(func: Any) -> str:
    """The current source of ``func``, found by NAME rather than by line number.

    Falls back to `inspect.getsource` when the file cannot be parsed or the name is not a
    module-level def — a lambda, a closure, something built at runtime. The fallback carries the
    original hazard, and that is the honest trade: a helper that raised on those cases would just
    push callers back to the unsafe call.
    """
    target = getattr(func, "__wrapped__", func)
    name = getattr(target, "__name__", "")
    path = inspect.getsourcefile(target)
    if not name or not path or not Path(path).is_file():
        return inspect.getsource(target)

    try:
        text = Path(path).read_text(encoding="utf-8")
        tree = ast.parse(text)
    except (OSError, SyntaxError):
        return inspect.getsource(target)

    qual = getattr(target, "__qualname__", name)
    wanted = [p for p in qual.split(".") if p != "<locals>"]
    node = _find(tree.body, wanted)
    if node is None or node.end_lineno is None:
        return inspect.getsource(target)
    return _span(text, node)


def _span(text: str, node: _Def) -> str:
    """Whole lines from the first decorator through the last line of the body.

    NOT `ast.get_source_segment`, which starts at the `def` and so drops the decorators, and
    starts them at `col_offset` so the first line has no leading whitespace — which makes
    `textwrap.dedent` a no-op on a method, because the common prefix of the block is then
    empty. The result was neither the original text nor a dedented one.

    Both defects were found by session 0d, on the one call site this helper had already been
    put behind, and both are the failure this module exists to prevent, reproduced in
    miniature: the reader hands back text that differs from what the caller believes it asked
    for, and says nothing. The quiet direction is the same one, too —
    `assert "@mcp.tool()" not in source_of(fn)` was green forever.

    Taking whole lines keeps the decorators, and keeps every line's original indentation, so
    the dedent has a real common prefix to remove and the result parses as code.
    """
    first = min([d.lineno for d in getattr(node, "decorator_list", [])] + [node.lineno])
    lines = text.splitlines(keepends=True)[first - 1 : node.end_lineno]
    return textwrap.dedent("".join(lines))


def _find(body: list[ast.stmt], path: list[str]) -> _Def | None:
    """Walk a dotted qualname through nested classes and defs."""
    if not path:
        return None
    head, rest = path[0], path[1:]
    for node in body:
        if not isinstance(node, _Def):
            continue
        if node.name != head:
            continue
        return _find(node.body, rest) if rest else node
    return None


def attribute_names(tree: ast.AST) -> set[str]:
    """Every ``x.attr`` name read anywhere in ``tree``.

    Attribute names rather than keyword arguments, because what a translator seam
    does is READ a value off a producer: ``head_sha=mr.head_sha`` and
    ``diff_refs=ForgeDiffRefs(base_sha=mr.diff_refs.base_sha, ...)`` both count,
    and the second is why a keyword scan would lose a whole nested message.

    Exposed separately from :func:`attributes_read` so a caller that already
    holds a parsed node — a gate that reads its module once and walks it — uses
    the same walk rather than a second copy of it.
    """
    return {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}


def _module_privates_called(tree: ast.AST, module: Any) -> set[str]:
    """Module-private functions ``tree`` calls by bare name."""
    return {
        n.func.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id.startswith("_")
        and hasattr(module, n.func.id)
    }


def attributes_read(func: Any, *, depth: int = 1) -> set[str]:
    """Attribute names ``func`` reads, IT AND the module-private helpers it calls.

    ## Why one frame down, and why not the whole module

    Both ends were measured, on two independent gates written within three
    minutes of each other by two sessions:

    * Scanning only the function's own body FALSELY REFUSES a correct refactor.
      Move a nested message construction into a helper — no behaviour change —
      and every field of the nested message reads as dropped. A gate that
      refuses correct work is worse than none: the next person weakens it until
      it refuses nothing.
    * Scanning the whole MODULE is the opposite failure and the quieter one.
      Every field is read SOMEWHERE in a servicer, so the answer becomes yes
      always — measured as 23 of 23 fields "carried", on an input where the scan
      could not have said otherwise.

    So the seam is the function PLUS the module-private functions it calls.
    ``depth`` defaults to 1 because nothing here delegates two frames; raising it
    is a deliberate act, and the caller's control must then pin the deeper case
    or the widening is invisible.

    Reads through :func:`source_of`, so it survives an edit landing mid-run.
    ``inspect.getsource`` resolves through a line number frozen at import and can
    silently return a NEIGHBOURING function's body — for a gate like this that
    means PASSING by reading the wrong code.
    """
    target = getattr(func, "__wrapped__", func)
    module = sys.modules.get(getattr(target, "__module__", ""))
    tree = ast.parse(textwrap.dedent(source_of(target)))
    names = attribute_names(tree)
    if depth > 0 and module is not None:
        own = getattr(target, "__name__", "")
        for helper in _module_privates_called(tree, module) - {own}:
            names |= attributes_read(getattr(module, helper), depth=depth - 1)
    return names
