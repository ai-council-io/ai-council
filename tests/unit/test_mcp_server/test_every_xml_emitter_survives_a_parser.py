"""Every XML emitter in this server, judged by a round trip through a parser (AF-280).

AF-229 made the XML seam a pair of inverses and gated it — but only over the
renderers that build a KNOWLEDGE element. The population it never counted is the
rest of the server: a syntactic sweep found interpolations in attribute and text
position going past ``xml_text`` / ``xml_attr`` / ``quoteattr`` in ``formatters``,
``graph``, ``conventions_tool`` and their neighbours. Most of those are counts —
``len(...)``, a score, an offset — which need no escaping at all, so a syntactic
rule is the wrong judge: it flags the harmless majority and tells you nothing
about the rest. The judge has to be a parser, as it already is for knowledge.

## The population is derived, and it is a SUPERSET of the AF-229 one

:func:`_roster` walks the AST of every module under ``mcp_server`` and takes every
function whose f-string literals contain an XML open tag — not just
``<knowledge``. A renderer added tomorrow lands in the roster without anyone
remembering this file.

## The judge is a ROUND TRIP, not parseability — and that distinction is the file

The obvious check is "does the output parse". It is not enough, and the gap is
exactly the one an injection aims at::

    <entry title="…">text </title><injected/> more</entry>

An unescaped ``</title>`` inside a text node can close an element early and leave
something that a parser accepts and that says something the renderer did not mean.
Parseability answers "is this well-formed"; the question is "did the value survive".

So each renderer is executed over a payload whose every string is :data:`POISON`,
the output is parsed, and the poison must come back out of the TREE — from a text
node or an attribute value — character for character. Poison that reaches the raw
output and cannot be recovered from the tree was consumed as markup, which is the
silent half above.

## Four verdicts, and only one of them is a failure

    clean           the poison came back intact: this renderer escapes what it interpolates
    leak            the poison reached the output and did NOT come back  -> FAILS THE GATE
    not_exercised   no poison reached the output. NOT the same as "prints only counts",
                    which is what this line used to say: a renderer can also refuse the
                    payload the driver built, and until 2026-08-27 a guard as ordinary as
                    `if not isinstance(refusal, dict)` put ten emitters here — the
                    driver's limitation stated as a property of the subject
    undriveable     the generic driver could not call it (needs a gateway, needs a shape
                    the driver does not synthesise)

``not_exercised`` and ``undriveable`` are DECLARED: they are counted and named in
:func:`test_the_uncovered_population_is_declared`, because a gate that judges what
it reached and says nothing about what it never reached is the same shape as the
defect it guards.

## What this gate cannot do, stated here rather than in a report

**A function is not an emission site.** One run through a renderer takes ONE path;
``format_architecture_history`` builds tags by f-string, by ``+`` concatenation and
with an interpolated tag NAME, and a single poisoned call reaches only some of
them. Counting functions is what makes the roster stable — a peer verified that
non-f-string concatenation and interpolated tag names add 10 emission sites and
zero functions — but it also means "the function came back clean" is weaker than
"every tag it can print is clean".

**The driveable subset is biased safe.** A renderer with simple arguments is easy
to drive and tends to have simple output; the thick renderers are the hard ones to
drive and the likely place for a leak. So a low leak count over the driveable set
is not an estimate of the leak count over the whole set.

Both limits were named by a reviewing session before this file was written, and
neither is repaired by trying harder — they are properties of driving a renderer
from outside.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib
import inspect
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Awaitable
from typing import Any

import pytest
from mcp_server.tools import formatters
from mcp_server.xml_text import xml_attr, xml_text

MCP_ROOT = pathlib.Path(formatters.__file__).resolve().parents[1]

#: An f-string literal containing this is building markup. Deliberately loose: the
#: judge decides whether a renderer is correct, so the roster only has to decide
#: whether a function is in the conversation at all.
_OPEN_TAG = re.compile(r"<\s*/?[a-zA-Z][a-zA-Z0-9_]*")

#: Every XML predefined entity plus a closing tag, so a renderer that forgets to
#: escape produces something a parser either rejects or silently re-reads. The
#: leading and trailing tokens are the two marks — see :data:`HEAD` / :data:`TAIL`.
POISON = 'xmlhead3 xmlhead3 a < b & c > d "quoted" </title> xmltail7'

#: ARRIVAL, searched in the RAW output. It leads the payload, so it survives both
#: escaping and a renderer that CUTS the value short — which is what makes it a
#: statement about arrival alone.
#:
#: It appears TWICE, and that is not belt-and-braces. A renderer may slice from a
#: caller-supplied OFFSET rather than from the start — `_body_window_lines` does —
#: and a single leading mark is then clipped by the slice, sending a renderer that
#: DOES emit the value into "not exercised". Measured: with one mark, reverting that
#: renderer's escaping left this gate green.
HEAD = "xmlhead3"

#: SURVIVAL, searched in the PARSED tree. It trails the markup, so it is present
#: only if the whole payload came back.
TAIL = "xmltail7"

#: Present in the raw output only if the value went in UNESCAPED. This is what
#: separates "escaped correctly, then truncated" from "leaked, then cut short" —
#: two states that are otherwise identical, because both leave a short prefix.
RAW_MARKUP = "< b & c >"

#: The judge's own control input. Unlike POISON this is WELL-FORMED markup, so a
#: renderer that drops it into a text node unescaped produces output that PARSES —
#: and whose text node no longer contains it. A judge that only asks "did this
#: parse" is green here, which is why the round trip exists.
PARSES_BUT_INJECTS = "</row><injected/><row>"

#: Verdicts. Only LEAK fails the gate; the rest are declared populations.
#: Renderers whose leak is REAL and whose fix is a product decision, not a
#: rendering one. Each entry states the cost of escaping, because an exemption
#: without a reason is indistinguishable from an oversight — and
#: :func:`test_every_exemption_still_leaks` fails when one stops applying, so a
#: stale exemption cannot quietly widen into a licence.
DECLARED_EXEMPTIONS: dict[str, str] = {
    "tools/export.py:28::export_project_knowledge": (
        "The element wraps a JSON bundle the caller is meant to SAVE. Escaping it "
        "makes the response well-formed and the payload unusable — the agent would "
        "have to undo one layer before writing the file, which no caller does today. "
        "The leak is real: a knowledge body containing '<' breaks the whole response. "
        "Escape it (and say so in the tool's docstring), or hand the bundle over some "
        "other way — either is an owner's call about a user-facing format, not a fix "
        "this gate should make on its own. Filed in the tracker under AF-280."
    ),
}

CLEAN, LEAK = "clean", "leak"
NOT_EXERCISED, TRUNCATED, UNDRIVEABLE = "not_exercised", "truncated", "undriveable"
VERDICTS = (CLEAN, LEAK, TRUNCATED, NOT_EXERCISED, UNDRIVEABLE)


# ---------------------------------------------------------------------------
# The roster, derived from the code rather than listed
# ---------------------------------------------------------------------------

def _fstring_literal(node: ast.JoinedStr) -> str:
    return "".join(
        part.value for part in node.values
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
    )



#: A regex is not markup. `telemetry/fingerprints.py` PARSES this server's output, so its
#: patterns carry an opening tag and emit nothing. Discriminated by SHAPE, not by filename:
#: a file list would be the hand-maintained registry this gate exists to avoid, and the
#: next parser written elsewhere would walk straight past it.
_REGEX_SYNTAX = re.compile(r"\\b|\(\?|\\d|\\w|\\s|\[\^")


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """Ids of Constants that are docstrings — prose ABOUT markup is not markup."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) \
                and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant):
            ids.add(id(body[0].value))
    return ids


def _matched_not_emitted(tree: ast.AST) -> set[int]:
    """Ids of string Constants that are COMPARED against, not written.

    `default_result_fingerprint` reads `"<degraded" in text` and
    `text.startswith("<error")` — it MEASURES this server's markup and emits none.
    Those are not regexes, so `_REGEX_SYNTAX` cannot see them; what marks them is
    their POSITION. Judged per constant rather than per function, so a renderer that
    both emits and inspects markup still enters the roster on its emitting half.
    """
    matched: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for side in [node.left, *node.comparators]:
                if isinstance(side, ast.Constant):
                    matched.add(id(side))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in {"startswith", "endswith", "count", "find", "index",
                                       "split", "rsplit", "partition", "search", "match"}:
            for arg in node.args:
                if isinstance(arg, ast.Constant):
                    matched.add(id(arg))
    return matched


def _builds_markup(node: ast.AST, skip: set[int]) -> bool:
    """True when this function opens a tag, in an f-string OR a flat string constant.

    The f-string half alone MISSED a real emitter, found by two peer sessions who each
    wrote an independent second derivation of this population:
    `knowledge_tool.py::_delivery_crossing_notice` writes `'  <delivery_crossing>'` and
    its closing tag as FLAT CONSTANTS on separate lines, so no `JoinedStr` in it carries
    a tag at all.

    It cannot leak today — everything it interpolates is an `int` or an entry from a
    module-level constant table — and that is exactly why it belongs here. The day a
    payload is interpolated into that notice, a roster built on f-strings alone would
    have stayed silent instead of going red.
    """
    for piece in ast.walk(node):
        if isinstance(piece, ast.JoinedStr) and _OPEN_TAG.search(_fstring_literal(piece)):
            return True
        if isinstance(piece, ast.Constant) and isinstance(piece.value, str) \
                and id(piece) not in skip \
                and _OPEN_TAG.search(piece.value) \
                and not _REGEX_SYNTAX.search(piece.value):
            return True
    return False


def _outermost(tree: ast.AST) -> dict[int, str]:
    """``id(node) -> name of the module-level function it lives in``.

    A closure is reachable only through whatever encloses it, so a roster entry for a
    nested `render` needs the name of the function that will run it. Seven entries sat
    in `undriveable` under "nested — not a module attribute", which named the driver's
    reach rather than anything about the emitter: `_Section.render` is a real emitter
    and its markup reaches the reader on every curation report.
    """
    owner: dict[int, str] = {}

    def descend(node: ast.AST, top: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                owner[id(child)] = top
            descend(child, top)

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            descend(node, node.name)
    return owner


def _roster() -> list[tuple[str, str, str]]:
    """``(module, function, label)`` for every function that builds XML.

    ``function`` is ``outer.inner`` for a closure, so the driver can reach it through
    the module attribute that runs it; ``label`` keeps the emitter's own name and line.
    """
    found: list[tuple[str, str, str]] = []
    for path in sorted(MCP_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        skip = _docstring_nodes(tree) | _matched_not_emitted(tree)
        enclosing = _outermost(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if not _builds_markup(node, skip):
                continue
            rel = path.relative_to(MCP_ROOT)
            module = "mcp_server." + rel.with_suffix("").as_posix().replace("/", ".")
            outer = enclosing.get(id(node))
            # The line number is in the label because two functions in one module CAN
            # share a name — `knowledge_tool.py` has two `render`s — and a label that
            # collides makes the verdict dict drop one of them with nothing to say so.
            # Measured: 98 functions walked, 97 verdicts reported.
            reachable = f"{outer}.{node.name}" if outer else node.name
            found.append((module, reachable, f"{rel.as_posix()}:{node.lineno}::{node.name}"))
    return found


# ---------------------------------------------------------------------------
# The poisoned payload
# ---------------------------------------------------------------------------

class _PoisonRows(list):  # type: ignore[type-arg]
    """Rows that are also callable, and the two readings may differ.

    `str` defines neither `keys`, `values` nor `items`, so nothing is shadowed; what had
    to be resolved was that a renderer reads the SAME name two ways, and for `items` the
    two ways want DIFFERENT shapes:

        page.items      a paginated result's ROWS      -> iterate rows
        data.items()    the mapping protocol            -> iterate (key, value) PAIRS

    Serving pairs to both put `_orphan_section` back in `undriveable` under
    `tuple indices must be integers` — the renderer read `row["fqn"]` on a tuple. So the
    call result is held separately from what iteration yields; where they coincide,
    `called` is simply omitted.
    """

    def __init__(self, rows: Any, called: Any = None) -> None:
        super().__init__(rows)
        self._called = list(rows) if called is None else called

    def __call__(self) -> Any:
        return self._called


class _Poison(str):
    """Poison that answers as a STRING and as a MAPPING at the same time.

    A renderer reads its payload both ways — ``data["x"]``, ``data.get("x", 0)``,
    ``str(value)`` — and the annotation does not say which a given key will be. A
    poison that is only a mapping makes ``row.get("message") or ""`` fall to the
    empty string, and the emission site that interpolates it is then never
    exercised: the gate goes green over a line it never ran. Measured — that is
    exactly how ``format_problems``'s message field escaped the first version of
    this file, and the mutation that should have caught it passed.

    Where a renderer states the KIND it expects, through a ``.get`` default, the
    poison mirrors it: a count stays a count so an escaping rule is never asked of
    a number. Where it states nothing, the poison is prose, because prose is the
    thing that has to survive.
    """

    def __new__(cls, value: str = POISON) -> _Poison:
        return super().__new__(cls, value)

    def get(self, key: object, default: object = None) -> Any:  # noqa: ARG002
        return _poison_like(default)

    def __getitem__(self, key: Any) -> Any:
        """Index like a CONTAINER, not like the string this also is.

        `str.__getitem__` on an integer returns one CHARACTER, so a renderer reading
        `payload[0].get("name")` — the ordinary shape for a list of rows — got a
        one-character string and died on `.get`. Measured: **17 of 32** renderers the
        driver could not run failed exactly there, and the reason it recorded said
        `'str' object has no attribute 'get'` while the payload it handed over was a
        `_Poison`. The character was the missing step between those two facts.

        A slice still slices: only integer and other non-string keys become poison,
        because a slice of prose is prose and a renderer taking `body[:400]` is
        capping a field rather than picking a row out of a container.
        """
        if isinstance(key, slice):
            # A slice stays POISON, carrying the sliced text. Returning a bare `str`
            # kept the truncation observable and cost the container reading entirely:
            # `stale[:MAX_STALE_ROWS]` handed back prose, iterating it yielded single
            # CHARACTERS, and the next `.get` raised — which is how five section
            # builders and every renderer downstream of them sat in `undriveable`
            # under the reason `'str' object has no attribute 'get'`.
            #
            # Both readings survive because they are answered by different methods:
            # the sliced TEXT is what `body[:400]` caps (so a cut field still reads as
            # cut, and `truncated` still fires), while `__iter__` below ignores the text
            # and hands out rows. The instrument no longer has to guess, at slice time,
            # which of the two the renderer meant.
            return _Poison(str.__getitem__(self, key))
        return _Poison()

    def __getattr__(self, name: str) -> Any:
        """Answer ATTRIBUTE reads too — the largest single reason a renderer would not drive.

        `__getattr__` runs only when normal lookup fails, so every `str` method still
        resolves to `str`'s own and `.startswith(...)` keeps returning a bool.

        Measured before this existed: of 33 renderers the driver could not run, **19**
        died on `AttributeError: 'str' object has no attribute '…'` — a payload read as
        `row.name` / `entry.title` rather than `row["name"]`. Filing those as
        "undriveable" put the instrument's own debt in a bucket that reads as a property
        of the subject, and the two are only separable by naming the reason, which is
        why the driver records one.

        A dunder is NOT answered: returning poison for `__iter__` or `__len__` would make
        the payload claim protocols it cannot honour, and the renderer would then fail
        somewhere further in with a reason that no longer names the cause.
        """
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return _Poison()

    def __iter__(self) -> Any:
        """Iterate as a CONTAINER of rows, not as a sequence of characters.

        Found by traceback, after two guesses that moved nothing.
        `_render_binding_diagnostics` does `[c for c in per_condition if c.get(...)]`,
        and iterating a `str` subclass hands out one-character strings, so the very
        next `.get` raised `'str' object has no attribute 'get'`. That message names
        the CHARACTER, never the payload, which is why reading it twice suggested the
        wrong repair twice.

        Two elements, matching what `_argument_for` builds for a `list` annotation, so
        a renderer that dedupes or counts rows sees a plural.

        Declared explicitly rather than left to `__getattr__`: `str` already supplies
        `__iter__`, so attribute fallback never fires for it, and answering protocols
        by accident is what the `__getattr__` docstring above refuses to do.
        """
        return iter((_Poison(), _Poison()))

    # `keys` / `values` / `items` answer BOTH ways, because renderers read them both
    # ways and the poison cannot know which. `page.items` is a paginated result's ROWS
    # — plain data — while `data.items()` is the mapping call; a plain method satisfies
    # the second and hands the first a bound method, and `for row in page.items` then
    # dies with `'method' object is not iterable`. Four emitters sat in `undriveable`
    # on exactly that, which is a fact about this instrument, not about them.
    #
    # A property returning a CALLABLE list satisfies both: the attribute IS the rows,
    # and calling it returns the same rows.
    @property
    def keys(self) -> _PoisonRows:
        return _PoisonRows(["poisoned"])

    @property
    def values(self) -> _PoisonRows:
        return _PoisonRows([_Poison(), _Poison()])

    @property
    def items(self) -> _PoisonRows:
        return _PoisonRows([_Poison(), _Poison()], called=[("poisoned", _Poison())])

    # Ordering against a NUMBER. `cluster["size"] > MAX_CLUSTER_MEMBERS` is the ordinary
    # shape for a renderer deciding whether to abbreviate, and `str.__gt__` returns
    # NotImplemented against an int, so the renderer left the population over a
    # comparison rather than over anything it emits. String ordering is delegated
    # untouched, so sorting prose still sorts prose.
    def _ordered(self, other: object, op: str) -> Any:
        if isinstance(other, str):
            return getattr(str, op)(self, other)
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            return getattr(int(self), op)(other)
        return NotImplemented

    def __gt__(self, other: object) -> Any:
        return self._ordered(other, "__gt__")

    def __lt__(self, other: object) -> Any:
        return self._ordered(other, "__lt__")

    def __ge__(self, other: object) -> Any:
        return self._ordered(other, "__ge__")

    def __le__(self, other: object) -> Any:
        return self._ordered(other, "__le__")

    # Arithmetic against a NUMBER, for the same reason as the comparisons above:
    # `page.offset + i` is how a renderer numbers a row, and `str.__add__` against an
    # int raises. String concatenation is delegated untouched, so poison joined to
    # prose is still prose and still carries the marker.
    def __add__(self, other: object) -> Any:
        if isinstance(other, str):
            return _Poison(str.__add__(self, other))
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            return int(self) + other
        return NotImplemented

    def __radd__(self, other: object) -> Any:
        if isinstance(other, str):
            return _Poison(other + str(self))
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            return other + int(self)
        return NotImplemented

    # Subtraction is UNAMBIGUOUS in a way addition is not: `str` has no `__sub__` at all,
    # so `a - b` between two payload values can only ever have been arithmetic. Both
    # operands therefore read as numbers, poison or not — `cluster["size"] - shown` is
    # the shape, and it was the last reading keeping two emitters out of the population.
    def __sub__(self, other: object) -> Any:
        return int(self) - _as_number(other)

    def __rsub__(self, other: object) -> Any:
        return _as_number(other) - int(self)

    # A renderer that reaches for a number gets one. Without these, `int(row["age"])`
    # raises on prose and the whole renderer drops out of the population — the gate
    # would then be silent about it rather than judging it.
    def __int__(self) -> int:
        return 1

    def __float__(self) -> float:
        return 1.0


def _as_number(value: object) -> int | float:
    """A number from anything the poison may be asked to do arithmetic with."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return int(value)  # type: ignore[call-overload]


def _poison_like(default: object) -> Any:
    if isinstance(default, bool):
        return True
    if isinstance(default, int):
        return 1
    if isinstance(default, float):
        return 1.0
    if isinstance(default, list):
        return [_Poison(), _Poison()]
    return _Poison()


class _PoisonMapping(dict):  # type: ignore[type-arg]
    """Poison for a renderer that asks ``isinstance(payload, dict)`` before reading it.

    :class:`_Poison` answers ``.get`` and ``[...]`` and is still a ``str``, so a guard
    written as ``if not isinstance(refusal, dict): return []`` takes the early exit and
    the renderer emits nothing. The driver then files it :data:`NOT_EXERCISED` — a bucket
    documented as "a renderer that prints only counts", which is not what happened.

    Measured 2026-08-27: **10 of the 26** silent emitters carried such a guard, and a
    mutation stripping ``xml_attr`` from one of them (``_upsert_refusal_notice``) left
    the gate GREEN with every count unmoved. Same class as the three rounds before it —
    the driver's own limitation filed as a property of the subject — one protocol in.

    What the two shapes are for: a guard names the kind it wants, and a ``.get`` with no
    default cannot say which. ``_delivery_crossing_notice`` wants a LIST out of the same
    read that ``_upsert_refusal_notice`` wants a MAPPING out of, and no single object is
    both. So the driver tries each in turn rather than guessing — the same trade the
    ``honour_defaults`` retry already makes, and for the same reason: a renderer reached
    with a slightly odd value beats one the gate never reaches.
    """

    def __init__(self, inner: Any = None) -> None:
        # Seeded so a renderer that iterates keys or tests truthiness sees a payload
        # rather than an empty mapping — an empty dict passes `isinstance` and then
        # fails `if not data`, which lands right back in the silent bucket.
        super().__init__({"fqn": _Poison(), "title": _Poison(), "name": _Poison()})
        self._inner: Any = inner or _Poison

    def get(self, key: object, default: object = None) -> Any:  # noqa: ARG002
        """Mirror the KIND the caller states, exactly as :meth:`_Poison.get` does.

        A stated default is the author saying what type this key holds; with no default
        the shape is the pass's business, which is what ``_inner`` carries.
        """
        return self._inner() if default is None else _poison_like(default)

    def __missing__(self, key: Any) -> Any:
        return self._inner()


#: The payload shapes the driver tries, in order, and it declares them rather than
#: counting them: a shape added without a line here fails
#: :meth:`TestTheDriverDeclaresTheShapesItTries.test_every_shape_is_named`.
POISON_SHAPES: tuple[tuple[str, Any], ...] = (
    ("prose — a str that also answers .get and [...]", None),
    ("mapping of mappings", lambda: _PoisonMapping(_PoisonMapping)),
    (
        "mapping of row lists",
        lambda: _PoisonMapping(
            lambda: _PoisonRows([_PoisonMapping(_PoisonMapping) for _ in range(2)]),
        ),
    ),
)


def _argument_for(
    param: inspect.Parameter, *, honour_defaults: bool = True, mapping: Any = None,
) -> Any:
    """A poisoned argument, chosen from the annotation the author wrote.

    A parameter whose default is a STRING or a BOOL keeps that default. Those are
    layout and mode — ``indent="    "``, ``semantic=False`` — not caller data, and
    poisoning one manufactures a leak in a renderer that has none. A gate that cries
    wolf gets its real findings dismissed along with the false ones.

    The rule stops there deliberately. Honouring EVERY default was tried and cost
    more than it bought: a ``= None`` default means "a value of some type, absent
    here", so passing None back raises inside the renderer and drops it out of the
    population — measured, 45 undriveable became 61, and a renderer the gate cannot
    reach is worse than one it reaches with a slightly odd value.
    """
    # A str/bool default is honoured unconditionally under a MAPPING shape, not only on
    # the first pass. Those shapes exist to reach a PAYLOAD behind an `isinstance` guard,
    # and a parameter whose author default is a string is not one — `fmt_contradictions(entry,
    # indent="    ")` handed a mapping for `indent` would render its repr into the markup and
    # be reported as a LEAK it does not have (seen first on a renderer since removed). A gate
    # that cries wolf gets its real findings dismissed with the false ones, and the `= ""`-is-really-a-payload case the
    # second pass was built for is already covered by the prose shape.
    if (honour_defaults or mapping is not None) and isinstance(param.default, str | bool):
        return param.default
    annotation = param.annotation
    text = annotation if isinstance(annotation, str) else getattr(
        annotation, "__name__", str(annotation),
    )
    if "list" in text:
        return [_Poison(), _Poison()] if mapping is None else _PoisonRows(
            [mapping(), mapping()],
        )
    if "bool" in text:
        return True
    if "int" in text:
        return 2
    if "float" in text:
        return 1.0
    return _Poison() if mapping is None else mapping()


# ---------------------------------------------------------------------------
# The judge
# ---------------------------------------------------------------------------

#: An element's opening tag and nothing else — what an emitter returns when its caller
#: writes the body and the closing tag (`enforcement._brief_tag`). An escaped attribute
#: holds neither `<` nor `>`, so a value that leaked one does not match here.
_LONE_OPENER = re.compile(r"\s*<([A-Za-z_][\w.:-]*)\b[^<>]*(?<!/)>\s*")


def _closed(rendered: str) -> str:
    """``rendered`` with the closing tag a lone opener's caller would write after it."""
    opener = _LONE_OPENER.fullmatch(rendered)
    return f"{rendered}</{opener.group(1)}>" if opener else rendered


def _recovered_values(rendered: str) -> list[str] | None:
    """Every attribute value and text node of ``rendered``, or None if it will not parse."""
    try:
        root = ET.fromstring(f"<root>{_closed(rendered)}</root>")  # noqa: S314 — our own output
    except ET.ParseError:
        return None
    values: list[str] = []
    for element in root.iter():
        values.extend(element.attrib.values())
        for piece in (element.text, element.tail):
            if piece:
                values.append(piece)
    return values


def judge(
    rendered: str,
    poison: str = POISON,
    head: str = HEAD,
    raw_markup: str = RAW_MARKUP,
) -> str:
    """Round-trip verdict for one rendered string.

    ONE marker cannot carry this, and that is the whole design. A single trailing
    mark answers "did the payload survive whole" and is then read as "did anything
    arrive" — so its absence means *either* "never reached this renderer" *or*
    "reached it and was cut short", and those land in the same silent bucket. A
    leading mark has the mirror fault: it survives a leak's truncation and would
    read as intact.

    So the two questions get one marker each:

        HEAD, in the RAW output      did the value ARRIVE
        the whole poison, in the TREE did it SURVIVE escaping

    and the gap between them is not swept into "not exercised" — it is
    :data:`TRUNCATED`, a renderer this gate cannot judge, named rather than hidden.
    Measured before it was built: a renderer that escapes correctly and caps its
    field landed in ``not_exercised``, and so did a leak that had been cut short.
    32 of the emitters here carry a bound of some kind.
    """
    if raw_markup and raw_markup in rendered:
        # FIRST, and the order is the finding. Unescaped markup in the raw output is a
        # leak whatever else the function did. Asking "did the poison come back" before
        # this lets a function with TWO emission sites hide one behind the other: the
        # correct site returns the value from the tree, the answer is CLEAN, and the
        # leaking branch is never reached because it requires the value to be missing.
        # Measured on a constructed input — predicted LEAK, the old order said CLEAN.
        return LEAK
    if head not in rendered:
        return NOT_EXERCISED
    values = _recovered_values(rendered)
    if values is None:
        return LEAK
    if any(poison in value for value in values):
        return CLEAN
    return TRUNCATED


def _drive(module_name: str, function_name: str) -> tuple[str, str]:
    """``(verdict, detail)`` for one roster entry."""
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 — the reason is the point
        return UNDRIVEABLE, f"import: {type(exc).__name__}: {exc}"
    outer, _, _inner = function_name.partition(".")
    # A closure is driven through the function that runs it, which is also the only way
    # production ever runs it: `_stale_section(...).fit(budget)` calls its nested
    # `render`, and the markup that closure writes is in the lines the caller receives.
    # The verdict is therefore about the OUTPUT the emitter contributes to, which is
    # what a leak is a property of — see `_fitted`.
    target = getattr(module, outer, None)
    target = getattr(target, "fn", target)  # unwrap an @mcp.tool()
    if target is None:
        return UNDRIVEABLE, f"neither {outer} nor an enclosing function is a module attribute"
    # One pass per payload shape, stopping at the first that reaches the renderer. A
    # SHAPE the driver cannot build is the driver's limitation, and filing it as
    # `not_exercised` states it as a property of the subject — the mistake this gate has
    # now made three times running, each time one protocol further in.
    verdict, detail = NOT_EXERCISED, ""
    for shape_name, mapping in POISON_SHAPES:
        outcome = _drive_once(module, target, mapping)
        if outcome is None:
            continue
        verdict, detail = outcome
        if verdict is not NOT_EXERCISED:
            # Name the shape only when it was not the ordinary one, so the detail column
            # stays empty for the common case and carries information when it is not.
            return verdict, "" if mapping is None else f"reached as {shape_name}"
    return verdict, detail


def _drive_once(module: Any, target: Any, mapping: Any) -> tuple[str, str] | None:
    """One payload shape against one renderer, or ``None`` when the shape did not run.

    ``None`` rather than ``undriveable``: a shape that raises says nothing about the
    renderer while another shape is still untried, and recording the first failure as
    the verdict would put the driver's first guess in the subject's column.
    """
    try:
        with _gateway_stubbed(module):
            rendered = _call(target, honour_defaults=True, mapping=mapping)
        # A default is honoured happily and the poison then never enters, so the
        # renderer is filed `not_exercised` — indistinguishable from one that prints
        # only counters. Measured 2026-08-26 with a mutation: a leaking renderer
        # carrying `payload: str = ""` landed in `not_exercised` and the gate stayed
        # GREEN. Retrying on a weak VERDICT, not only on an exception, is the fix.
        if HEAD not in _as_markup_or_blank(rendered):
            with _gateway_stubbed(module):
                poisoned = _call(target, honour_defaults=False, mapping=mapping)
            if HEAD in _as_markup_or_blank(poisoned):
                rendered = poisoned
    except Exception:  # noqa: BLE001 — see the retry
        # Second pass, poisoning the parameters whose defaults were honoured. Taking the
        # author's default is right when the renderer RUNS with it and wrong when it does
        # not: a `= ""` that the body then calls `.get` on is a mode marker in the
        # signature and a payload in the body. Retrying beats dropping a renderer out of
        # the population over the driver's guess about its arguments.
        try:
            with _gateway_stubbed(module):
                rendered = _call(target, honour_defaults=False, mapping=mapping)
        except Exception as exc:  # noqa: BLE001 — the reason is the point
            if mapping is not None:
                return None
            detail = f"{type(exc).__name__}: {exc}".replace("\n", " ")[:120]
            return UNDRIVEABLE, detail
    markup = _as_markup(rendered)
    if markup is None:
        # `str()` on a dataclass gives its repr, which is not XML and would read as
        # a leak in a renderer that has none. A builder returning a section object is
        # reached through the caller that renders it, not here — declared, not judged.
        # Name what came back — and name what the RENDERER returned, not the `None` that
        # `_as_markup` just produced. Reading `type(rendered)` after rebinding `rendered`
        # printed `NoneType` for every member of this branch whatever it returned, which
        # is the same defect one level up: "returns a section object" was this branch's
        # blanket reason and was wrong for four of the five it covered.
        if mapping is not None:
            return None
        return UNDRIVEABLE, f"not rendered markup: returned {type(rendered).__name__}"
    return judge(markup), ""


def _as_markup_or_blank(value: object) -> str:
    """``_as_markup`` for judging arrival, with a non-string reading as no arrival."""
    markup = _as_markup(value)
    return markup if markup is not None else ""


async def _resolved(awaitable: Awaitable[Any]) -> Any:  # noqa: ANN401
    """Await anything awaitable, so `asyncio.run` gets the coroutine it demands.

    `asyncio.run` is typed for a Coroutine, while `inspect.isawaitable` narrows only
    to Awaitable — a real pyright error, not a stub quirk. Awaiting through a wrapper
    rather than switching the guard to `iscoroutine` keeps the driveable population
    the same: an emitter returning a Future or a custom __await__ still gets driven
    and judged instead of being quietly reclassified as undriveable.
    """
    return await awaitable


class _PoisonClient:
    """Answers every gateway call with a poisoned payload.

    Generic on purpose. A hand-written list of the methods these tools call is a
    registry, and the author who forgets to add one forgets it here too — the
    project's own rule against hand-maintained correctness. ``__getattr__`` means a
    tool calling a method nobody anticipated is still driven, and a method REMOVED
    upstream does not silently drop its renderer out of the population.
    """

    def __getattr__(self, _name: str) -> Any:
        async def _answer(*_a: object, **_k: object) -> Any:
            return _Poison()
        return _answer


def _async_const(value: Any) -> Any:
    async def _answer(*_a: object, **_k: object) -> Any:
        return value
    return _answer


#: What a tool module needs stubbed before it will run without a live gateway.
#: Each value is installed AS IS — the shape the module already calls. Wrapping
#: these in factories once installed the client OBJECT where the code calls
#: ``get_client()``, and the tell was that the verdict counts did not move at all:
#: a stub that fails leaves every renderer exactly as undriveable as before.
_GATEWAY_STUBS: dict[str, Any] = {
    "get_client": lambda: _PoisonClient(),
    "resolve_project": _async_const("proj"),
    "resolve_repo": _async_const(POISON),
    "current_task_id": lambda *_a, **_k: "task-1",
}


@contextlib.contextmanager
def _gateway_stubbed(module: Any) -> Any:
    """Install the stubs this module actually declares, and put back what was there.

    Only names the module ALREADY defines are replaced — patching in a name a module
    never had would make the driver test a code path the product does not have.
    """
    saved = {}
    for name, factory in _GATEWAY_STUBS.items():
        if hasattr(module, name):
            saved[name] = getattr(module, name)
            setattr(module, name, factory)
    try:
        yield
    finally:
        for name, original in saved.items():
            setattr(module, name, original)


def _call(target: Any, *, honour_defaults: bool, mapping: Any = None) -> Any:
    """Invoke a renderer with poisoned arguments, KEYWORD-ONLY ones included.

    Keyword-only parameters were absent from the first version, and seven renderers left
    the population with `missing required keyword-only argument` — filed as "the driver
    cannot build this shape" when the truth was that the driver never tried.
    """
    args, kwargs = [], {}
    #: Every list handed in, with the length it had on the way in. A renderer that
    #: APPENDS to a caller's list is emitting — `_format_arch_subsystems(subs, lines)`
    #: returns None and writes six elements into `lines`, which its caller then joins.
    #: Reading the return value alone filed four such emitters `undriveable` under the
    #: reason "returns a section object", which was not what they returned at all.
    accumulators: list[tuple[list[Any], int]] = []
    for name, param in inspect.signature(target).parameters.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        value = _argument_for(param, honour_defaults=honour_defaults, mapping=mapping)
        if isinstance(value, list):
            accumulators.append((value, len(value)))
        if param.kind is param.KEYWORD_ONLY:
            kwargs[name] = value
        else:
            args.append(value)
    rendered = target(*args, **kwargs)
    if inspect.isawaitable(rendered):
        rendered = asyncio.run(_resolved(rendered))
    if _as_markup(rendered) is None:
        # Only the TAIL, and only when the list actually grew. The poison rows the
        # driver seeded carry the marker themselves, so judging the whole list would
        # report arrival for a renderer that appended nothing — a green verdict over a
        # line that never ran, which is the failure this whole file exists to refuse.
        for accumulated, was in accumulators:
            if len(accumulated) > was:
                return accumulated[was:]
    return rendered


def _as_markup(value: object) -> str | None:
    """The rendered markup of ``value``, or None if this is not a renderer's output.

    A renderer that returns LINES is still rendering — joining them is what its own
    caller does — so a ``list[str]`` is markup. Anything else is a builder handing a
    structure onward, and judging its ``repr`` would invent a leak.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(line, str) for line in value):
        return "\n".join(value)
    fitted = _fitted(value)
    if fitted is not None:
        return fitted
    rows = getattr(value, "rows", None)
    if isinstance(rows, list) and all(isinstance(line, str) for line in rows):
        # A section object wraps the lines its caller will join. The markup is right
        # there; refusing to look declared five renderers unjudgeable over packaging
        # rather than over anything about their output.
        #
        # SECOND, not first, and the order is load-bearing. When `rows` won, a section
        # whose rows happen to be plain strings was judged on its ROWS ALONE — its
        # wrapper, header and omission marker never rendered. `_orphan_section` passed
        # `clean` that way while its own header interpolated `page.total` and
        # `page.offset` raw: the verdict was produced over output with the leaking
        # lines cut out of it. `fit` is the production path and strictly more complete,
        # so it goes first and this stays as the fallback for sections that cannot fit.
        return "\n".join(rows)
    return None


#: A budget no section can exhaust, so what comes back is the axis rendering ITSELF
#: rather than the budget cutting it. A realistic budget would file an escaping defect
#: as `truncated` — the page's arithmetic answering a question about escaping.
_UNBOUNDED_BUDGET = 10**9


def _fitted(value: object) -> str | None:
    """The markup of a section object, rendered the way its caller renders it.

    A builder returning a section was filed `undriveable` with the reason "returns a
    section object" — six of them — and the `rows` branch above could not reach them
    because THESE sections hold rows that are themselves `list[str]`: an entry line and
    its `<why>`, grouped so a cut falls between rows rather than between a row and its
    reason. `all(isinstance(line, str))` is False, and the section fell through.

    `fit` is not a workaround for that: it is the production path. `_render_stale` is
    literally `_stale_section(data).fit(budget)`, so calling it judges what the reader
    receives — wrapper, note and omission marker included — instead of the rows alone.

    It also runs the section's NESTED `render`, which is the only way that closure is
    ever executed. Seven roster entries are such closures, and they are driven through
    their enclosing builder for exactly this reason (see `_enclosing`).

    A section whose `fit` raises stays `undriveable` with the reason it raised — the
    instrument's own debt named, rather than hidden behind "not rendered markup".
    """
    fit = getattr(value, "fit", None)
    if not callable(fit):
        return None
    lines = fit(_UNBOUNDED_BUDGET)
    if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
        return "\n".join(lines)
    return None


def _verdicts() -> dict[str, tuple[str, str]]:
    verdicts = {label: _drive(module, name) for module, name, label in _roster()}
    assert len(verdicts) == len(_roster()), "two emitters collapsed onto one label"
    return verdicts


@pytest.fixture(scope="module")
def verdicts() -> dict[str, tuple[str, str]]:
    return _verdicts()


# ---------------------------------------------------------------------------
# The controls, which run BEFORE the population is trusted
# ---------------------------------------------------------------------------

def _correct_renderer(value: object) -> str:
    return f'<row name="{xml_attr(value)}">{xml_text(value)}</row>'


def _leaking_renderer(value: object) -> str:
    return f'<row name="{value}">{value}</row>'


def _renderer_that_only_counts(items: list[Any]) -> str:
    return f'<rows count="{len(items)}" />'


def _renderer_guarded_by_isinstance(payload: dict[str, Any]) -> str:
    """Reads nothing unless the payload is REALLY a mapping — and then leaks.

    The shape of `_upsert_refusal_notice`, `fmt_degraded` and eight more: a guard that
    a `str`-subclass poison can never satisfy, so the emission site below it is never
    reached and the function is filed as if it had nothing to emit.
    """
    inner = payload.get("held_by")
    if not isinstance(inner, dict):
        return ""
    return f'<row name="{inner.get("name", "")}">{inner.get("name", "")}</row>'


class TestTheDriverReachesPastAnIsinstanceGuard:
    """The control for the mapping shapes. Three leaks were found the day they were
    added, and without this the three read as luck rather than as reach.

    It asserts the DIFFERENCE, not just the catch: the same renderer must be silent
    under the prose shape and caught under a mapping one. A control that only shows the
    catch cannot tell a new capability from one that was always there.
    """

    def test_the_prose_shape_cannot_reach_it(self) -> None:
        assert _drive_once(sys.modules[__name__], _renderer_guarded_by_isinstance, None) == (
            NOT_EXERCISED, "",
        ), "the guard must defeat the prose poison, or this control proves nothing"

    def test_a_mapping_shape_reaches_it_and_the_leak_is_caught(self) -> None:
        verdicts = [
            _drive_once(sys.modules[__name__], _renderer_guarded_by_isinstance, mapping)
            for _name, mapping in POISON_SHAPES
            if mapping is not None
        ]
        assert any(v is not None and v[0] == LEAK for v in verdicts), (
            "no mapping shape reached a renderer behind an isinstance guard — the shapes "
            "are decorative and the leaks they found were reached some other way"
        )


class TestTheDriverDeclaresTheShapesItTries:
    """Enumerate what the instrument can BUILD, not what it happened to return.

    The same duty the roster walk already carries one level up. A shape added without a
    line here changes every count in this file with nothing saying so.
    """

    def test_every_shape_is_named(self) -> None:
        names = [name for name, _mapping in POISON_SHAPES]
        assert len(names) == 3, (
            "a payload shape was added or removed without updating this count — say what "
            f"the driver now builds: {names}"
        )
        assert len(set(names)) == len(names), "two shapes share a name in the detail column"
        assert POISON_SHAPES[0][1] is None, (
            "the prose shape must stay FIRST: it is the one that carries text, and a "
            "mapping tried first would report the mapping's reach for renderers the prose "
            "shape already reaches"
        )


class TestTheJudgeDiscriminates:
    """Three controls. Without them a green population says nothing."""

    def test_a_correct_renderer_is_clean(self) -> None:
        assert judge(_correct_renderer(POISON)) == CLEAN

    def test_a_leaking_renderer_is_caught(self) -> None:
        assert judge(_leaking_renderer(POISON)) == LEAK

    def test_the_driver_does_not_cry_wolf_on_a_renderer_that_only_counts(self) -> None:
        """A renderer printing nothing but a count must not read as a leak.

        This is the control the ITEM asks for — a renderer with no leak. It proves
        the driver does not manufacture failures; it says nothing about the judge.
        """
        assert judge(_renderer_that_only_counts([1, 2, 3])) == NOT_EXERCISED

    def test_an_emitter_of_an_opening_tag_alone_is_judged_by_its_attributes(self) -> None:
        """`_brief_tag` returns `<brief …>`; its caller closes the element after the body.

        Parsed as it stands, that fragment is not XML, and the parse failure read as a
        leak: a correctly escaped opener was the gate's only red. The raw-markup branch
        still runs first, so an opener that does leak stays a leak.
        """
        assert judge(f'<brief target="{xml_attr(POISON)}">') == CLEAN
        assert judge(f'<brief target="{POISON}">') == LEAK

    def test_a_correct_renderer_that_truncates_is_not_called_clean_or_untested(self) -> None:
        """The measured gap that produced the two-marker design.

        A renderer may escape perfectly and still cut the field — `_cap_line`,
        a 400-char snippet, `snippet_lines`, the response budgets. Under a single
        trailing mark that renderer read as `not_exercised`: correct work, filed as
        untested, in the direction that looks calm.
        """
        capped = f"<row>{xml_text(POISON[:20])}</row>"
        assert judge(capped) == TRUNCATED, "a capped-but-correct field must be named, not hidden"

    def test_a_clean_site_does_not_mask_a_leaking_one_beside_it(self) -> None:
        """One function, two emission sites: the correct one hid the leaking one.

        The verdict is per FUNCTION, so "did the poison come back from the tree" is
        answered by ANY site. A function that escapes correctly in one place and
        leaks in another therefore returned CLEAN, and the leak branch — which
        requires the value to be missing — was unreachable. Coverage loss is the
        cheap half of this defect; this is the expensive half, a finding discarded.

        Fixed by ORDER, not by a new bucket: raw markup in the output is a leak
        regardless of what any other site managed to return intact.
        """
        payload = f"{HEAD} {HEAD} </note><injected/><note> {TAIL}"
        rendered = (
            f"<row>{xml_text(payload)}</row>"   # correct site — recovers the payload
            f"<note>{payload}</note>"           # leaking site — and its injection PARSES
        )
        assert _recovered_values(rendered) is not None, "the leak must PARSE, or the "\
            "parse-failure branch catches it and the masking is never reached"
        assert judge(rendered, poison=payload, head=HEAD, raw_markup="<injected/>") == LEAK, (
            "unescaped markup in the output was not called a leak, because another site in "
            "the same function returned its value intact. The raw-markup check must run "
            "BEFORE the tree check — the order of these branches is not style, it decides "
            "whether a leak standing beside a clean sibling is reported at all."
        )

    def test_a_leak_is_not_excused_by_being_truncated(self) -> None:
        """The other half, and the reason RAW_MARKUP exists.

        "escaped then cut" and "leaked then cut" both leave a short prefix, so the
        length tells them apart not at all. The unescaped markup in the RAW output
        does: it is there only when the value went in raw.
        """
        leaked = f"<row>{POISON[:30]}</row>"
        assert RAW_MARKUP in leaked, "the control must actually carry raw markup"
        assert judge(leaked) == LEAK

    def test_the_judge_sees_an_injection_that_parses_cleanly(self) -> None:
        """The control aimed at the JUDGE rather than at the driver.

        ``PARSES_BUT_INJECTS`` is well-formed markup, so the leaking renderer's
        output parses cleanly — a judge that asks only "did this parse" is green
        here. The round trip is what fails it: the value cannot be read back.
        """
        rendered = f"<row>{PARSES_BUT_INJECTS}</row>"
        assert _recovered_values(rendered) is not None, "control input must PARSE"
        assert judge(rendered, poison=PARSES_BUT_INJECTS, head="injected",
                     raw_markup="<injected/>") == LEAK


# ---------------------------------------------------------------------------
# The population
# ---------------------------------------------------------------------------

class TestEveryEmitterSurvivesTheRoundTrip:

    def test_the_roster_is_not_empty(self) -> None:
        """A walk that finds nothing would make every assertion below vacuous."""
        roster = _roster()
        assert len(roster) > 50, f"roster collapsed to {len(roster)} — the walk is broken"

    def test_the_roster_covers_the_knowledge_subset(self) -> None:
        """AF-229's population is a SUBSET of this one, checked rather than assumed."""
        names = {label.split("::")[-1] for _m, _n, label in _roster()}
        for known in ("_format_knowledge_entry", "_format_knowledge_list"):
            assert known in names, f"{known} fell out of the roster"

    def test_no_emitter_leaks(self, verdicts: dict[str, tuple[str, str]]) -> None:
        leaks = sorted(
            label for label, (verdict, _d) in verdicts.items()
            if verdict == LEAK and label not in DECLARED_EXEMPTIONS
        )
        assert not leaks, (
            "a poisoned value did not survive the round trip through a parser — "
            "interpolate it through xml_attr() in an attribute or xml_text() in "
            "element text:\n  " + "\n  ".join(leaks)
        )

    def test_every_exemption_still_leaks(
        self, verdicts: dict[str, tuple[str, str]],
    ) -> None:
        """An exemption that no longer applies must fail, not sit there.

        A list of names the gate skips is the hand-maintained registry this project
        forbids — unless the list is itself checked. So each entry must still be a
        LEAK: fix the renderer and the exemption fails until it is deleted, which is
        the only way a skip-list cannot outlive its reason.
        """
        stale = sorted(
            label for label in DECLARED_EXEMPTIONS
            if verdicts.get(label, ("absent", ""))[0] != LEAK
        )
        assert not stale, (
            "these exemptions no longer describe a leak — delete them:\n  "
            + "\n  ".join(stale)
        )

    def test_the_uncovered_population_is_declared(
        self, verdicts: dict[str, tuple[str, str]],
    ) -> None:
        """The gate says what it did NOT reach, and refuses to reach almost nothing.

        The floor is on the EXERCISED share. It is not a quality bar — it is a
        tripwire for the driver silently losing its grip on the codebase, which
        would otherwise look exactly like a clean run.
        """
        exercised = [name for name, (v, _d) in verdicts.items() if v in (CLEAN, LEAK)]
        assert len(exercised) >= 10, (
            f"only {len(exercised)} of {len(verdicts)} emitters were exercised — "
            "the driver has lost its grip, and an unexercised population cannot "
            "be evidence of anything"
        )

    def test_the_coverage_frame_is_printed_beside_the_verdict(
        self, verdicts: dict[str, tuple[str, str]], capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Print the share, not the count — the count alone reads as the whole.

        ``clean=23`` is heard as "twenty-three renderers are clean". What it says is
        "twenty-three of ninety-seven were ASKED". The two silent buckets are this
        gate's declared limit, and a limit that the reader has to reconstruct by
        subtracting four numbers is a limit nobody reconstructs.

        ``undriveable`` deserves its own sentence, because it does not grow at
        random: the renderers that fall out are the ones that do the MOST with a
        value — parse it, index it, coerce it — and those are where a leak would
        live. Widening the poison moved this gate's blind spot onto worse ground,
        and that is the opposite of what a rising ``clean`` count suggests.
        """
        total = len(verdicts)
        counted = {v: sum(1 for x, _d in verdicts.values() if x == v) for v in VERDICTS}
        answered = counted[CLEAN] + counted[LEAK]
        with capsys.disabled():
            print(
                f"\n  XML round trip over {total} emitters: "
                f"answered {answered} ({answered * 100 // total}%), "
                f"silent {total - answered} ({(total - answered) * 100 // total}%)"
                f"\n    clean {counted[CLEAN]}  leak {counted[LEAK]}"
                f"  truncated {counted[TRUNCATED]}"
                f"  not_exercised {counted[NOT_EXERCISED]}"
                f"  undriveable {counted[UNDRIVEABLE]}"
                f"\n    leaks among the ANSWERED: {counted[LEAK]}/{answered}"
                f" — the base rate over what was asked. The silent "
                f"{(total - answered) * 100 // total}% is not evidence of anything.",
            )
        assert sum(counted.values()) == total, "a verdict escaped the declared buckets"

    def test_the_walk_declares_what_it_can_see(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Print the NODE KINDS the roster predicate examines — not the count it found.

        A count reads as a population. This walk once reported a confident roster while
        blind to a whole syntactic kind (plain string constants), found by two peer
        sessions who each wrote an independent derivation. A second scan of mine repeated
        the shape one level down: it inspected keyword arguments only, so positional ones
        were invisible, and "9 untraced" was really 26.

        Neither blindness signalled anything — what the walk DID parse it parsed correctly,
        so the answer looked whole. Peer formulation, taken verbatim: enumerate what the
        instrument can SEE, not what it returned. Then a missing kind is visible before a
        run rather than after somebody's question.
        """
        seen = (
            "ast.JoinedStr — literal parts of an f-string",
            "ast.Constant — plain string, excluding docstrings, regexes and compared operands",
        )
        blind = (
            "a tag whose NAME is interpolated: f'<{tag}>' leaves only < and > as literals",
            "markup assembled character-wise: '<' + name + '>'",
            "emission from outside this tree (prompt-factory YAML in packages/shared)",
        )
        with capsys.disabled():
            print("\n  the roster walk EXAMINES:")
            for kind in seen:
                print(f"    + {kind}")
            print("  it is BLIND to:")
            for kind in blind:
                print(f"    - {kind}")
            print("  complete IF no function emits solely through a variable tag name —"
                  " one family does: formatters._render_rows / _render_membered take their"
                  " tag text from the closed set _ARCH_SECTIONS and are judged THROUGH"
                  " format_architecture, which this round trip drives with poisoned data.")
        assert len(seen) == 2, "a kind was added to the walk without being declared here"


# ---------------------------------------------------------------------------
# The SECOND population: assembly seams.
#
# Everything above judges functions whose BODY builds a tagged f-string, so the
# roster and its two controls share one blind spot — an emitter written in a shape
# the AST walk does not recognise is invisible to all of them. Proposed by a peer
# session: judge a function by what it RETURNED instead, which reads no source at
# all and is therefore blind somewhere else (it cannot see what will not drive).
#
# What it found is NOT a missed emitter — the roster held. It found the tools that
# ASSEMBLE what roster helpers rendered. Their own bodies build no markup, so the
# walk skips them by construction, and until this ran nothing judged the seam where
# a tool wraps a helper's output in its own envelope.
#
# Derived, never listed: an assembly seam is "an @mcp.tool that is not in the
# roster and whose driven output is markup". A hand-written list here would be the
# registry this file exists to avoid, and the author who forgets a tool forgets it
# in both places.
# ---------------------------------------------------------------------------


def _assembly_seams() -> dict[str, str]:
    """``label -> rendered markup`` for every tool that assembles without emitting."""
    roster_labels = {label for _m, _n, label in _roster()}
    seams: dict[str, str] = {}
    for path in sorted(MCP_ROOT.rglob("*.py")):
        rel = path.relative_to(MCP_ROOT).as_posix()
        module_name = "mcp_server." + rel[:-3].replace("/", ".")
        # Importing these STARTS a StreamableHTTP server as an import side effect,
        # so driving them would run a live process rather than render text.
        if module_name in {"mcp_server.server", "mcp_server.main", "mcp_server.__main__"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if not any("tool" in ast.unparse(d) for d in node.decorator_list):
                continue
            label = f"{rel}:{node.lineno}::{node.name}"
            if label in roster_labels:
                continue
            try:
                module = importlib.import_module(module_name)
            except Exception:  # noqa: BLE001 — a module that will not import has no seam
                continue
            target = getattr(module, node.name, None)
            target = getattr(target, "fn", target)
            if target is None:
                continue
            # BOTH argument shapes, and the more informative verdict wins. Breaking
            # on the first SUCCESS is what made the first version of this gate
            # vacuous: a tool whose parameter carries a default (`payload: str = ""`)
            # renders happily with that default, the poison never enters, and the
            # seam is filed as clean. Caught by a mutation that stayed green — the
            # gate had no teeth until this loop stopped short-circuiting.
            rendered = None
            for honour in (False, True):
                try:
                    with _gateway_stubbed(module):
                        candidate = _as_markup(_call(target, honour_defaults=honour))
                except Exception:  # noqa: BLE001 — the other shape may still drive
                    continue
                if candidate is None:
                    continue
                if rendered is None or HEAD in candidate:
                    rendered = candidate
                if HEAD in candidate:
                    break
            # An XML answer, not prose that happens to contain an angle bracket.
            # A tool that answers in MARKDOWN may carry angle brackets that are not
            # markup (a placeholder, an HTML comment marker); judging it as XML
            # reported a leak that did not exist, and escaping it would be damage.
            if rendered and rendered.lstrip().startswith("<"):
                seams[label] = rendered
    return seams


class TestTheAssemblySeamsSurviveAParser:
    """A tool that wraps a helper's markup must not break the round trip itself."""

    def test_the_seams_are_found_at_all(self) -> None:
        """A floor, because an empty population would pass every assertion below.

        Not a claim that the number is right — a claim that the derivation reached
        something. Measured 2026-08-26: 18.
        """
        assert len(_assembly_seams()) >= 5, (
            "no assembly seam was derived — the driver or the tool decorator "
            "predicate has stopped working, and the silence reads as 'all clean'"
        )

    def test_no_seam_eats_the_payload(self) -> None:
        """The verdict that matters: poison through the tool, recovered from the tree."""
        verdicts = {label: judge(text) for label, text in _assembly_seams().items()}
        leaking = sorted(lbl for lbl, v in verdicts.items() if v == LEAK)
        assert not leaking, (
            "a tool's own envelope ate the payload its helper escaped correctly: "
            + ", ".join(leaking)
        )
