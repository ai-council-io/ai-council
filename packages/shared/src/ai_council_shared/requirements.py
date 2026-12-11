"""The requirement notation — one reading for the analysis and for graph-service (KC-2.13, R-KR-45).

What it does not do: it reads TEXT. A mark on a test that is skipped, or never collected, counts as
the requirement's test; a mark is found only in the forms below, so a test that checks a
requirement without saying so is invisible. It never parses a language: a decorator is a line that
starts with `@pytest.mark.requirement(`, a comment a line that starts with `#` or `//`. A docstring
quoting the notation is therefore not a mark — the examples below are in backticks for that reason.

The three facts it reads:

* **A requirement** is a knowledge entry tagged `requirement` whose title starts with its number —
  `R-KR-45 · …`, `R-AUTH-3: …`: capital segments joined by hyphens, a number last. Its status is a
  tag (`status_of`).
* **A test names the requirements it checks** with a mark (`markers_in`):
  `@pytest.mark.requirement("R-KR-05", …)` on a Python function or class, the same call in the
  module's `pytestmark`, or — in any file whose comments start with `#` or `//` — a comment line
  `requirement: R-KR-38` above the test. The comment belongs to the nearest `it(`/`test(`/
  `describe(` below it, a `def`/`class`, or a smoke leg's quoted marker `"family[case]"`.
* **A tracker item names the requirements it closes** on its «Требования:» / «Requirements:» line
  (`requirements_named`); `R-KR-01…06` is a range. A number on any other line closes nothing. Whether
  it is still to be done is its `status-*` tag (`item_status_of`): an item done or withdrawn will
  close nothing more (KC-2.23); one in progress or deferred still will.

The numbers an item names are stored with the entry by its writer, beside the identity of the rule
that read them (`REQUIREMENTS_NAMED_RULE`, KR-51): a list carrying another identity is unread. The
identity is a digest of the rule's own source, so it does not see a change outside it — the `re`
module of another Python reading a pattern otherwise — and it needs the source files at hand, which
every image of the product carries.
"""
from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from ai_council_shared.program_status import ITEM_STATUSES

#: The tag that makes a knowledge entry a requirement.
REQUIREMENT_TAG = "requirement"

#: A requirement's number: capital segments joined by hyphens, a number last (`R-KR-45`).
_ID = r"[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-\d+"
REQUIREMENT_ID = re.compile(rf"\b({_ID})\b")
_LEADING_ID = re.compile(rf"^\s*({_ID})(?![\w-])")

#: The files whose marks are read: code a test can live in. Documentation quotes the notation.
MARKED_EXTENSIONS = frozenset({
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sh", ".bash",
})

#: What the file inventory stores for a file of a marked kind it could not read. Its marks are
#: UNKNOWN — not "none" (an empty list) and not "never asked" (no value): the coverage read counts it
#: among the files it could not read, and "untested" is then not decided.
MARKS_UNREADABLE = "unreadable"

_PYTEST_MARK = re.compile(r"pytest\.mark\.requirement\(([^)]*)\)")
_COMMENT_MARK = re.compile(r"^\s*(?:#|//)\s*requirement:\s*(.+)$")
_DEFINITION = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)")
_JS_TEST = re.compile(r"\b(?:it|test|describe)(?:\.\w+)?\(\s*(['\"`])(.+?)\1")
_SMOKE_MARKER = re.compile(r"\"([\w.-]+\[[\w.-]+\])\"")
#: How far below a mark its test may start: decorators stack, a comment sits right above.
_LOOKAHEAD_LINES = 12

#: The status tags, strongest first: a withdrawn requirement is withdrawn whatever else it says.
_STATUSES = ("withdrawn", "partially-implemented", "not-implemented", "implemented")
STATUS_UNSTATED = "unstated"

#: A tracker item's status, read in three: withdrawn or done whatever else it says (strongest first), else
#: open when a word says it is still to be done — open, in progress, deferred (`program_status.ITEM_STATUSES`).
#: Any other `status-*` value is unstated, never open: read as open it would hide the requirement nobody is
#: going to close.
ITEM_STATUS_PREFIX = "status-"
ITEM_OPEN = "open"
_CLOSED_STRONGEST_FIRST = ("withdrawn", "done")
ITEM_CLOSED = frozenset(_CLOSED_STRONGEST_FIRST)
_STILL_TO_BE_DONE = ITEM_STATUSES - ITEM_CLOSED

_ITEM_LINE = re.compile(r"^\s*[-*]?\s*\**\s*(?:Требования|Requirements)\s*\**\s*:\s*\**(.*)$", re.IGNORECASE)
_RANGE = re.compile(rf"({_ID})\s*(?:…|\.\.\.?|–|—|-)\s*((?:{_ID})|\d+)")


@dataclass(frozen=True)
class Marker:
    """One requirement a test names: the number, the test, and the line of the mark (1-based)."""

    id: str
    test: str
    line: int


def requirement_id_of(title: str) -> str:
    """The number a requirement's title starts with; empty when it starts with none."""
    found = _LEADING_ID.match(title or "")
    return found.group(1) if found else ""


def status_of(tags: Iterable[str]) -> str:
    """A requirement's status, from its tags; `unstated` when no status tag is there."""
    held = set(tags)
    return next((status for status in _STATUSES if status in held), STATUS_UNSTATED)


def item_status_of(tags: Iterable[str]) -> str:
    """A tracker item's status — `open`, `done`, `withdrawn` — from its `status-*` tag; `unstated`
    when it carries none of them. An item in progress or deferred reads as `open`: it will still close
    what it names."""
    held = {tag[len(ITEM_STATUS_PREFIX):] for tag in tags if tag.startswith(ITEM_STATUS_PREFIX)}
    closed = next((status for status in _CLOSED_STRONGEST_FIRST if status in held), "")
    if closed:
        return closed
    return ITEM_OPEN if held & _STILL_TO_BE_DONE else STATUS_UNSTATED


def markers_in(path: str, text: str) -> tuple[Marker, ...]:
    """Every requirement the tests in ``text`` name, in file order, each test's number once."""
    if PurePosixPath(path).suffix.lower() not in MARKED_EXTENSIONS or "requirement" not in text:
        return ()
    lines = text.splitlines()
    found: dict[tuple[str, str], Marker] = {}
    for index, line in enumerate(lines):
        for number, test in _marks_on(lines, index, line):
            found.setdefault((number, test), Marker(number, test, index + 1))
    return tuple(found.values())


def _marks_on(lines: list[str], index: int, line: str) -> list[tuple[str, str]]:
    comment = _COMMENT_MARK.match(line)
    if comment:
        test = _test_below(lines, index) or f"line {index + 1}"
        return [(number, test) for number in REQUIREMENT_ID.findall(comment.group(1))]
    call = _PYTEST_MARK.search(line)
    if not call:
        return []
    stripped = line.lstrip()
    if stripped.startswith("@"):
        test = _definition_below(lines, index)
    elif stripped.startswith(("pytestmark", "pytest.mark.")) or _inside_pytestmark(lines, index):
        test = "<module>"
    else:
        return []
    if not test:
        return []
    return [(number, test) for number in REQUIREMENT_ID.findall(call.group(1))]


def _definition_below(lines: list[str], index: int) -> str:
    for line in lines[index + 1:index + 1 + _LOOKAHEAD_LINES]:
        found = _DEFINITION.match(line)
        if found:
            return found.group(1)
    return ""


def _test_below(lines: list[str], index: int) -> str:
    for line in lines[index + 1:index + 1 + _LOOKAHEAD_LINES]:
        for pattern, group in ((_DEFINITION, 1), (_JS_TEST, 2), (_SMOKE_MARKER, 1)):
            found = pattern.search(line) if pattern is not _DEFINITION else pattern.match(line)
            if found:
                return found.group(group)
    return ""


def _inside_pytestmark(lines: list[str], index: int) -> bool:
    """A mark on a line of its own inside a `pytestmark = [` list, read upwards to the list's start."""
    for line in reversed(lines[max(0, index - _LOOKAHEAD_LINES):index]):
        if line.lstrip().startswith("pytestmark"):
            return True
        if not line.startswith((" ", "\t")):
            return False
    return False


def requirements_named(body: str) -> frozenset[str]:
    """The requirements an item closes: the numbers on its «Требования:» / «Requirements:» lines."""
    named: set[str] = set()
    for line in (body or "").splitlines():
        item = _ITEM_LINE.match(line)
        if item:
            named |= _numbers_in(item.group(1))
    return frozenset(named)


def _numbers_in(text: str) -> set[str]:
    numbers = set(REQUIREMENT_ID.findall(text))
    for first, last in _RANGE.findall(text):
        numbers |= _expand(first, last)
    return numbers


def _expand(first: str, last: str) -> set[str]:
    prefix, _, start = first.rpartition("-")
    end = last.rpartition("-")[2] if "-" in last else last
    if last != end and not last.startswith(f"{prefix}-"):
        return set()  # `R-KR-01…R-AUTH-03` is two numbers, not a range
    low, high = int(start), int(end)
    if high < low or high - low > 999:
        return set()
    return {f"{prefix}-{n:0{len(start)}d}" for n in range(low, high + 1)}


def _rule_identity() -> str:
    """A digest of every part of the reading `requirements_named` gives a body: the patterns of a number, a line
    and a range with their flags, and the text of the functions that apply them."""
    parts = [
        _ID, REQUIREMENT_ID.pattern, str(REQUIREMENT_ID.flags), _ITEM_LINE.pattern, str(_ITEM_LINE.flags),
        _RANGE.pattern, str(_RANGE.flags), *(inspect.getsource(f) for f in (requirements_named, _numbers_in, _expand)),
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


#: The identity of the rule that reads an item's numbers — stored beside them, so a change of the notation makes
#: every stored list unread, with no version anybody has to remember to raise.
REQUIREMENTS_NAMED_RULE = _rule_identity()
