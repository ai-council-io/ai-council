"""One order over two tables, and the cursor that names a place in it.

A session's feed is the merge of `mcp_tool_call` and `client_hook_event`. Paging needs a TOTAL
order and `at` alone is not one: two rows routinely share a microsecond (a hook fires on the
call it describes), and the two tables' ids come from different sequences, so an id alone cannot
order them either. The order is therefore `(at, source rank, id)` — the instant, then which
table, then the row — and a cursor carries exactly those three.

## What it does NOT do

It does not survive a change to the rank constants or to the encoding: a cursor is held by one
open page for as long as a reader keeps it, never stored, so an old cursor meeting new code is
refused rather than misread. And it says nothing about tenancy — a cursor names a place, not a
right to read it; every read checks the scope for itself.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

#: Which table a row came from, as the order reads it. A tool call sorts before a hook event at
#: the same instant — an arbitrary choice that has to be SOME choice, because without it two
#: rows at one microsecond have no order and a page repeats one or steps over the other.
TOOL_CALL_RANK = 0
HOOK_EVENT_RANK = 1

_RANKS = (TOOL_CALL_RANK, HOOK_EVENT_RANK)

#: How many rows one page carries when the caller names no size, and the most it may ask for.
#: The producer owns both: a cap decided by the caller is not a cap. 200 rows is about what a
#: reader scrolls through at once, and the largest session measured here holds 8 658
#: (`tests/scale_profile.ROWS_IN_ONE_SESSION_FEED`).
DEFAULT_TIMELINE_PAGE = 200
MAX_TIMELINE_PAGE = 500


class CursorMalformedError(ValueError):
    """A cursor that cannot be read.

    Raised rather than swallowed: reading an unparseable cursor as "no cursor" answers with the
    newest page, and to a reader paging backwards that answer is indistinguishable from the
    right one — they land on the end of the feed again with nothing to say why.
    """


@dataclass(frozen=True)
class Cursor:
    """A place in the feed's order: the instant, the table, the row."""

    at: datetime
    rank: int
    row_id: int

    def key(self) -> tuple[datetime, int, int]:
        """The sort key this cursor stands for — the same one the rows carry."""
        return (self.at, self.rank, self.row_id)


def encode_cursor(*, at: datetime, rank: int, row_id: int) -> str:
    """`<microseconds since the epoch>:<rank>:<row id>` — sortable, opaque to the reader."""
    micros = int(at.timestamp() * 1_000_000)
    return f"{micros}:{rank}:{row_id}"


def parse_cursor(text: str) -> Cursor:
    """Read a cursor, or refuse it by name."""
    parts = text.split(":")
    if len(parts) != 3:
        msg = f"a feed cursor has three parts, this has {len(parts)}: {text!r}"
        raise CursorMalformedError(msg)
    try:
        micros, rank, row_id = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError as exc:
        msg = f"a feed cursor is three numbers: {text!r}"
        raise CursorMalformedError(msg) from exc
    if rank not in _RANKS:
        msg = f"a feed cursor names a table this feed does not have: {rank}"
        raise CursorMalformedError(msg)
    return Cursor(
        at=datetime.fromtimestamp(micros / 1_000_000, tz=UTC), rank=rank, row_id=row_id,
    )
