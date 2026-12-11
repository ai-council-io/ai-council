"""The code a placed finding points at — the lines the reviewer was shown, kept with it.

## What it does NOT do

* **It never shows a removed line.** An excerpt is the NEW side of the change: the code
  as it stands on the commit that was reviewed. A finding about a deleted line has no
  place (`Unplaceable.ONLY_REMOVED`), so it has no excerpt either.
* **It never reaches past the hunk the quote was found in.** The context is what the
  diff carried (git's three lines unless asked otherwise), not the file. The diff is the
  only copy of the code this service holds when it places a finding, and reading the
  file again later would show whatever the file holds THEN — code the reviewer may
  never have seen.
* **It does not keep a long quote whole.** At most `FOCUS_CAP` of the quoted lines are
  kept and the rest are COUNTED in `omitted`, never dropped in silence. A line longer
  than `LINE_CAP` characters is cut and ends in `LINE_CUT_MARK`, so a minified file
  cannot put a megabyte on a graph node.

## Why it is stored with the finding

Placement already matches the model's verbatim quote against the diff, so at that
moment the code knows exactly which new-side lines the finding is about. Keeping those
lines (and a little context) on the finding is the one way a reader can later see the
code the judgement was made on without a file-at-revision read, which no service in
this system offers (measured 2026-09-24: parser-service reads the checked-out tree only).

## Why it is ENCODED

A graph node property cannot hold a list of records, so the excerpt is stored as one
JSON string. Encoder and decoder live here together for the reason `failure_reasons`
keeps its codec beside its writer: two halves of one format in two files drift, and
the drift is silent.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: Lines of context kept on each side of the quoted lines, inside the hunk.
CONTEXT_LINES = 3

#: Quoted lines kept; the rest are counted in `Excerpt.omitted`.
FOCUS_CAP = 14

#: Characters kept of one line, and what ends a line that was cut.
LINE_CAP = 400
LINE_CUT_MARK = " …"

#: The encoded shape's version. A decoder that meets another refuses rather than guesses.
_FORMAT = 1


@dataclass(frozen=True)
class ExcerptLine:
    """One new-side line: its text without the diff marker, and whether the change added it."""

    text: str
    added: bool


@dataclass(frozen=True)
class Excerpt:
    """Consecutive new-side lines of one hunk, and which of them the finding is about.

    Line numbers are not stored per line: new-side lines are consecutive by construction,
    so line ``i`` is ``start_line + i``.
    """

    start_line: int
    lines: tuple[ExcerptLine, ...]
    focus_first: int
    focus_last: int
    #: Quoted lines beyond `FOCUS_CAP`, not shown. Zero when the whole quote is here.
    omitted: int = 0


@dataclass(frozen=True)
class NewSideLine:
    """A line that exists in the new file, as `anchoring` walks a hunk."""

    number: int
    text: str
    added: bool


def cut_excerpt(
    rows: Sequence[NewSideLine], *, first_line: int, length: int,
) -> Excerpt | None:
    """The excerpt around ``length`` quoted lines starting at ``first_line``.

    ``rows`` are ONE hunk's new-side lines in order. ``None`` when the quoted lines are
    not all among them — placement found them there, so this means the caller passed
    another hunk, and an excerpt of the wrong code is worse than none.
    """
    if not rows or length < 1:
        return None
    first_index = first_line - rows[0].number
    last_index = first_index + length - 1
    if first_index < 0 or last_index >= len(rows):
        return None
    shown_last = min(last_index, first_index + FOCUS_CAP - 1)
    omitted = last_index - shown_last
    lo = max(0, first_index - CONTEXT_LINES)
    # A cut quote shows no context after it: the lines that follow are still quoted
    # ones, and showing them as context would mislabel them.
    hi = shown_last if omitted else min(len(rows) - 1, shown_last + CONTEXT_LINES)
    return Excerpt(
        start_line=rows[lo].number,
        lines=tuple(
            ExcerptLine(text=_capped(row.text), added=row.added) for row in rows[lo : hi + 1]
        ),
        focus_first=first_line,
        focus_last=rows[shown_last].number,
        omitted=omitted,
    )


def _capped(text: str) -> str:
    return text if len(text) <= LINE_CAP else text[:LINE_CAP] + LINE_CUT_MARK


def encode_excerpt(excerpt: Excerpt) -> str:
    """The node property's value."""
    return json.dumps(
        {
            "v": _FORMAT,
            "start": excerpt.start_line,
            "lines": [[line.text, 1 if line.added else 0] for line in excerpt.lines],
            "focus": [excerpt.focus_first, excerpt.focus_last],
            "omitted": excerpt.omitted,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decode_excerpt(raw: object) -> Excerpt | None:
    """The stored excerpt, or ``None`` when there is none or it cannot be read.

    Absent (a finding placed before excerpts were kept, or never placed) and unreadable
    both answer ``None``, and only the second is logged: a reader shows no code either
    way, and a value that does not decode must not be drawn as code it does not hold.
    """
    if raw is None or not str(raw).strip():
        return None
    try:
        decoded = json.loads(str(raw))
        if not isinstance(decoded, dict) or decoded.get("v") != _FORMAT:
            raise ValueError("unknown excerpt format")  # noqa: TRY301 — one refusal path
        start = int(decoded["start"])
        focus_first, focus_last = (int(n) for n in decoded["focus"])
        lines = tuple(
            ExcerptLine(text=str(text), added=bool(added)) for text, added in decoded["lines"]
        )
        omitted = int(decoded.get("omitted", 0))
        end = start + len(lines) - 1
        if not lines or start < 1 or omitted < 0 or not (
            start <= focus_first <= focus_last <= end
        ):
            raise ValueError("excerpt bounds disagree")  # noqa: TRY301 — one refusal path
    except (ValueError, TypeError, KeyError):
        logger.warning("a stored review excerpt could not be read: %.200r", raw, exc_info=True)
        return None
    return Excerpt(
        start_line=start, lines=lines,
        focus_first=focus_first, focus_last=focus_last, omitted=omitted,
    )


__all__ = [
    "CONTEXT_LINES",
    "FOCUS_CAP",
    "LINE_CAP",
    "LINE_CUT_MARK",
    "Excerpt",
    "ExcerptLine",
    "NewSideLine",
    "cut_excerpt",
    "decode_excerpt",
    "encode_excerpt",
]
