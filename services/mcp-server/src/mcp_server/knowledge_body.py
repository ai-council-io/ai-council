"""One knowledge body, edited in one place or searched — pure string work, no store, no client.

What this does NOT do: it never reads or writes an entry. A replacement is computed on a body
somebody else read, and whether that body is still the stored one is the caller's
compare-and-set (`expected_content_hash`, AF-82). It matches LITERALLY — no regular expression,
no "replace all", one replacement per call — and every offset it names counts characters of the
stored body, never of the escaped text a tool prints.

Occurrences are counted with overlap ("aa" stands twice in "aaa"): a piece is replaced only when
exactly one place holds it, and a count that missed an overlapping second place would replace a
guess. Why a piece of text and not an offset: an offset goes stale with any edit above it, while
the piece proves the target is still there (`knowledge/note/0ec1798c909342cabd46e813ea9faba7`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: How many offsets a refusal names when a piece stands in more than one place.
AMBIGUOUS_OFFSETS_SHOWN = 10
#: Characters of each side shown where a sent piece parts from the body.
DIVERGENCE_SHOWN = 40
#: Matches one search call returns; the rest is reached through `next_offset`.
FIND_LIMIT = 30
#: The longest stretch of a body line a match is shown with.
MATCH_LINE_CHARS = 300
#: How far before a match the shown stretch of a long line starts.
_LEAD_BEFORE_MATCH = 100


@dataclass(frozen=True)
class Replaced:
    """The piece stood once: the body with it replaced."""

    body: str
    at: int
    removed: int
    inserted: int


@dataclass(frozen=True)
class NotFound:
    """The piece is not in the body: how much of its start is, and where the two part."""

    matched: int
    #: Where the matched start first stands; -1 when not even the first character does.
    at: int
    body_next: str
    sent_next: str


@dataclass(frozen=True)
class AlreadyApplied:
    """The piece is gone and its replacement stands — what a retry of an applied edit meets.

    Read as applied by the rule of the task, and that reading can be a coincidence: a short
    ``new`` stands in many bodies. So the miss travels with it, and the reader can see where the
    sent piece parted from the body.
    """

    new_at: int
    miss: NotFound


@dataclass(frozen=True)
class Ambiguous:
    """The piece stands in more than one place: how many, and the first few offsets."""

    count: int
    offsets: tuple[int, ...]


Replacement = Replaced | AlreadyApplied | NotFound | Ambiguous


def occurrences(body: str, piece: str, start: int = 0) -> list[int]:
    """Every offset at which ``piece`` stands in ``body`` from ``start``, overlaps included."""
    found: list[int] = []
    at = body.find(piece, start)
    while at != -1:
        found.append(at)
        at = body.find(piece, at + 1)
    return found


def compose_replacement(body: str, old: str, new: str) -> Replacement:
    """Replace the one occurrence of ``old`` with ``new``, or say why it cannot be done.

    ``old`` must not be empty — the caller refuses that before reading. An empty ``new`` cuts
    the piece; such a cut is never reported as already applied, because the empty string stands
    in every body and so cannot show that the cut happened.
    """
    places = occurrences(body, old)
    if len(places) == 1:
        at = places[0]
        return Replaced(body[:at] + new + body[at + len(old):], at, len(old), len(new))
    if places:
        return Ambiguous(len(places), tuple(places[:AMBIGUOUS_OFFSETS_SHOWN]))
    miss = _not_found(body, old)
    new_at = body.find(new) if new else -1
    return AlreadyApplied(new_at, miss) if new_at != -1 else miss


def _not_found(body: str, old: str) -> NotFound:
    """The longest leading part of ``old`` that stands in ``body``, by bisection.

    A prefix that stands somewhere makes every shorter prefix stand there too, so the length
    that still matches is monotone and bisection finds it in log2(len(old)) searches.
    """
    low, high = 0, len(old)
    while low < high:
        mid = (low + high + 1) // 2
        if body.find(old[:mid]) != -1:
            low = mid
        else:
            high = mid - 1
    at = body.find(old[:low]) if low else -1
    after = at + low if at != -1 else 0
    return NotFound(
        matched=low, at=at,
        body_next=body[after:after + DIVERGENCE_SHOWN] if at != -1 else "",
        sent_next=old[low:low + DIVERGENCE_SHOWN],
    )


@dataclass(frozen=True)
class BodyMatch:
    """One place a search found: its offset, and the stretch of its line shown with it."""

    offset: int
    line: str
    #: Where ``line`` starts in the body — the line's own start, or later when it was too long.
    line_from: int


@dataclass(frozen=True)
class BodyMatches:
    """What one search call found, from ``start`` to the end of the body."""

    total: int
    shown: tuple[BodyMatch, ...]
    #: The offset of the first match not shown, or None when every match is.
    next_offset: int | None
    case_sensitive: bool


def is_case_sensitive(query: str) -> bool:
    """The smart-case rule `grep_code` follows (`parser_service.code_search.compile_pattern`).

    A query without capitals ignores case; one capital makes the search exact. Written again
    here rather than imported: services do not import each other, and the rule is one line.
    """
    return any(c.isupper() for c in query)


def find_in_body(body: str, query: str, start: int = 0, limit: int = FIND_LIMIT) -> BodyMatches:
    """Every match of ``query`` from ``start``, counted; the first ``limit`` returned with lines.

    Literal, overlaps included, offsets in ``body`` itself — a case-insensitive search runs
    the compiled pattern over the body as it is, so no offset is taken from a lowered copy
    whose length could differ.
    """
    sensitive = is_case_sensitive(query)
    pattern = re.compile(re.escape(query), 0 if sensitive else re.IGNORECASE)
    offsets: list[int] = []
    match = pattern.search(body, start)
    while match is not None:
        offsets.append(match.start())
        match = pattern.search(body, match.start() + 1)
    shown = tuple(_match_line(body, at) for at in offsets[:limit])
    return BodyMatches(
        total=len(offsets), shown=shown,
        next_offset=offsets[limit] if len(offsets) > limit else None,
        case_sensitive=sensitive,
    )


def _match_line(body: str, at: int) -> BodyMatch:
    """The body line holding ``at``, or a stretch of it no longer than `MATCH_LINE_CHARS`."""
    line_start = body.rfind("\n", 0, at) + 1
    line_end = body.find("\n", at)
    line_end = len(body) if line_end == -1 else line_end
    if line_end - line_start <= MATCH_LINE_CHARS:
        return BodyMatch(at, body[line_start:line_end], line_start)
    shown_from = max(line_start, at - _LEAD_BEFORE_MATCH)
    shown_to = min(line_end, shown_from + MATCH_LINE_CHARS)
    return BodyMatch(at, body[shown_from:shown_to], shown_from)


def resolve_offset(offset: int, total: int) -> int:
    """An offset as a position in a body of ``total`` characters; a negative one counts from the end."""
    return max(0, total + offset) if offset < 0 else offset


@dataclass(frozen=True)
class BodyRead:
    """What a read asks of a body: where to start, how many characters, or what to look for."""

    offset: int = 0
    #: None — the window as usual; 0 — the header alone; N — at most N characters.
    max_chars: int | None = None
    find: str = ""


WHOLE_BODY = BodyRead()
