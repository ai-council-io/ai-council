"""A page that announces an empty result set must say what that emptiness means.

Audit AF-119. `list_knowledge` learned to distinguish "nothing matched all your
words" from "the project does not know about this"; every other search surface
returned `total="0"` and stopped. The reassuring reading of an empty page is the
wrong one often enough to matter — a caller who reads "the project has none"
goes and writes the thing that was already beside them.

## The population is DERIVED BY EXECUTION, not listed

Every `format_*` in the renderer module is called with an empty payload, and the
ones whose output announces an empty set (`total="0"` / `count="0"`) are the ones
that owe an answer. A hand-written list would be correct until the next renderer,
and would be written by whoever forgot to explain the last one.

## Two ways to satisfy it, and the second is a decision

1. **Explain in the output.** For a surface driven by the caller's WORDS, an
   empty page is ambiguous by construction and the page must say so.
2. **Declare in the docstring** why this surface's emptiness is unambiguous —
   `Empty means:` followed by the reason. That is the case for every renderer
   driven by an IDENTIFIER: nothing uses `p::X` is a fact about `p::X`, not a
   result about the caller's vocabulary.

The declaration lives at the function because that is where the next author
reads it — the project's own rule about mechanisms declaring their blind spots
where they are read, rather than in a report.
"""

from __future__ import annotations

import inspect
import re
from types import FunctionType

import pytest
from mcp_server.tools import formatters

_ANNOUNCES_EMPTY = re.compile(r'total="0"|count="0"')
_EXPLAINS = re.compile(r"no_matches|nothing matched|<none|not establish", re.IGNORECASE)
_DECLARES = re.compile(r"^\s*Empty means:", re.MULTILINE)


def _renderers() -> list[tuple[str, FunctionType]]:
    return [
        (name, fn)
        for name, fn in sorted(vars(formatters).items())
        if name.startswith("format_")
        and isinstance(fn, FunctionType)
        and inspect.signature(fn).parameters
    ]


def _announces_empty(fn: FunctionType) -> str | None:
    """The page this renderer produces for an empty payload, if it announces one."""
    try:
        out = str(fn({}))
    except Exception:  # noqa: BLE001 — a renderer that cannot take a bare dict is out of scope
        return None
    return out if _ANNOUNCES_EMPTY.search(out) else None


@pytest.fixture(scope="module")
def owing() -> list[tuple[str, FunctionType, str]]:
    found = [
        (name, fn, page)
        for name, fn in _renderers()
        if (page := _announces_empty(fn)) is not None
    ]
    # A walk that finds nothing passes every assertion below. The floor sits under
    # the count measured when this was written (8), not at it.
    assert len(found) >= 5, (
        f"only {len(found)} renderers announce an empty set — the walk is broken, "
        f"not the code"
    )
    return found


class TestAnEmptyPageIsNotLeftToTheReader:
    def test_every_such_page_either_explains_or_declares(
        self, owing: list[tuple[str, FunctionType, str]],
    ) -> None:
        silent = [
            name
            for name, fn, page in owing
            if not _EXPLAINS.search(page) and not _DECLARES.search(fn.__doc__ or "")
        ]
        assert not silent, (
            f"{silent} print an empty result set and say nothing about what it means. "
            f"Either explain it in the page (for a surface driven by the caller's words) "
            f"or add a docstring line starting 'Empty means:' saying why this surface's "
            f"emptiness is unambiguous"
        )

    def test_both_ways_of_satisfying_it_are_actually_in_use(
        self, owing: list[tuple[str, FunctionType, str]],
    ) -> None:
        """The control.

        With every renderer taking the same branch, a mutation that deleted the
        other branch of the check would pass. This fails if the suite ever stops
        exercising one of the two.
        """
        explained = [n for n, _fn, page in owing if _EXPLAINS.search(page)]
        declared = [n for n, fn, _p in owing if _DECLARES.search(fn.__doc__ or "")]
        assert explained, "no renderer explains an empty page in its output"
        assert declared, "no renderer declares why its emptiness is unambiguous"

    def test_a_declaration_gives_a_reason_rather_than_the_phrase(
        self, owing: list[tuple[str, FunctionType, str]],
    ) -> None:
        """`Empty means:` with nothing after it would satisfy the check and no reader."""
        for name, fn, _page in owing:
            doc = fn.__doc__ or ""
            for line in doc.splitlines():
                if line.strip().startswith("Empty means:"):
                    reason = line.split("Empty means:", 1)[1].strip()
                    assert len(reason) >= 20, f"{name}: 'Empty means:' carries no reason"
