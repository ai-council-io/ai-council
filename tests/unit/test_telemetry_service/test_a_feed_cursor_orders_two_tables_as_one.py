"""The cursor that gives two tables one order — and refuses what it cannot read.

A session's feed is the merge of two tables: MCP tool calls and client hook events. Paging it
needs a TOTAL order, and `at` alone is not one — two rows can share a microsecond, and the two
tables' ids come from different sequences. So the order is `(at, source rank, id)` and the
cursor carries exactly those three.

A malformed cursor is a caller fault and says so. The road it must not take is the quiet one:
reading an unparseable cursor as "no cursor" answers with the newest page, which looks like a
working answer to the wrong question — the reader pages backwards and lands on the end again.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from ai_council_telemetry.timeline_cursor import (
    HOOK_EVENT_RANK,
    TOOL_CALL_RANK,
    CursorMalformedError,
    encode_cursor,
    parse_cursor,
)


def test_a_cursor_survives_the_round_trip() -> None:
    at = datetime(2026, 10, 15, 12, 30, 45, 123_456, tzinfo=UTC)

    cursor = parse_cursor(encode_cursor(at=at, rank=HOOK_EVENT_RANK, row_id=4242))

    assert (cursor.at, cursor.rank, cursor.row_id) == (at, HOOK_EVENT_RANK, 4242)


def test_the_order_breaks_a_tie_by_source_then_id() -> None:
    """Two rows at the same instant still have one order, or a page can repeat or skip them."""
    at = datetime(2026, 10, 15, 12, 30, 45, 123_456, tzinfo=UTC)
    call = parse_cursor(encode_cursor(at=at, rank=TOOL_CALL_RANK, row_id=9))
    hook = parse_cursor(encode_cursor(at=at, rank=HOOK_EVENT_RANK, row_id=1))
    later_call = parse_cursor(encode_cursor(at=at, rank=TOOL_CALL_RANK, row_id=10))

    assert call.key() < hook.key(), "a tool call and a hook event at one instant have no order"
    assert call.key() < later_call.key(), "two calls at one instant have no order"


@pytest.mark.parametrize(
    "text",
    ["", "not-a-cursor", "123", "123:4", "abc:0:1", "123:9:1", "123:0:xyz", "123:0:1:extra"],
)
def test_a_cursor_that_cannot_be_read_is_refused(text: str) -> None:
    """Never silently: reading it as 'no cursor' answers the newest page to a reader asking
    for an older one, and that answer is indistinguishable from the right one."""
    with pytest.raises(CursorMalformedError):
        parse_cursor(text)
