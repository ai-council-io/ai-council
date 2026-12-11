"""A page of a session's feed carries what a page needs to be readable as one.

Three things, each of which a reader is wrong without: the size of the whole session (200 rows
of 8 658 is not a short session), the cursors to walk from here, and the gaps of THIS window —
including one hanging off the edge the page reaches, which is the edge a reader is looking at.

And a cursor it cannot read is refused by name. The road this forbids is the quiet one: reading
an unreadable cursor as "no cursor" answers with the newest page, which to a reader paging
backwards looks exactly like the right answer.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_proto.ai_council.telemetry.v1 import GetSessionTimelineRequest
from ai_council_shared.tenant_scope import scope_every_company
from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler
from ai_council_telemetry.timeline_cursor import HOOK_EVENT_RANK, encode_cursor
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from tests.unit.test_telemetry_service.test_read_path import FakeRepository, _Gap

if TYPE_CHECKING:
    from collections.abc import Sequence


def _entry(at: datetime, label: str) -> Any:
    from ai_council_telemetry.storage.session_read_storage import TimelineEntry

    return TimelineEntry(
        at=at,
        kind="hook_event",
        label=label,
        duration_ms=0,
        success=True,
        attributes={},
        address_keys=(),
        cursor=encode_cursor(at=at, rank=HOOK_EVENT_RANK, row_id=abs(hash(label)) % 10_000),
    )


def _rows(count: int, *, start: datetime) -> Sequence[Any]:
    return [_entry(start + timedelta(seconds=i), f"event-{i}") for i in range(count)]


@pytest.mark.asyncio
async def test_the_page_says_how_big_the_session_is_and_where_to_walk() -> None:
    repo = FakeRepository()
    repo.timeline_entries = list(_rows(3, start=datetime(2026, 10, 15, 12, tzinfo=UTC)))
    repo.timeline_total = 8_658
    repo.timeline_older_cursor = repo.timeline_entries[0].cursor
    handler = ReadPathHandler(repo)  # type: ignore[arg-type]

    resp = await handler.get_session_timeline(
        GetSessionTimelineRequest(session_id="s-1", scope=scope_every_company(), limit=3),
    )

    assert resp.total_entries == 8_658, (
        "a page that does not say what it is a part of reads as the whole trail"
    )
    assert resp.older_cursor == repo.timeline_entries[0].cursor
    assert resp.newer_cursor == "", "this page ends the session; nothing lies after it"
    assert [e.cursor for e in resp.entries] == [e.cursor for e in repo.timeline_entries], (
        "the rows reached the wire without the place each sits in"
    )
    assert repo.timeline_calls[0]["limit"] == 3, "the asked-for page size never reached the store"


@pytest.mark.asyncio
async def test_a_cursor_the_feed_cannot_read_is_refused_by_name() -> None:
    repo = FakeRepository()
    handler = ReadPathHandler(repo)  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as caught:
        await handler.get_session_timeline(
            GetSessionTimelineRequest(
                session_id="s-1", scope=scope_every_company(), before="not-a-cursor",
            ),
        )

    assert caught.value.status == GRPCStatus.INVALID_ARGUMENT, (
        "an unreadable cursor answered as the newest page is indistinguishable from the page "
        "the reader asked for"
    )
    assert "cursor" in str(caught.value.message or "").lower()


@pytest.mark.asyncio
async def test_a_gap_against_the_edge_this_page_reaches_is_still_drawn() -> None:
    """The page that ENDS the session is asked over the session's own end.

    A gap after the last recorded row is exactly the loss a reader of a live session needs to
    see — the session went quiet because events stopped arriving, not because it finished. A
    window bounded by the last ROW would drop it (the containment error AF-371 measured, one
    layer up).
    """
    repo = FakeRepository()
    start = datetime(2026, 10, 15, 12, tzinfo=UTC)
    repo.timeline_entries = list(_rows(2, start=start))
    repo.timeline_older_cursor = repo.timeline_entries[0].cursor
    repo.span = (start, start + timedelta(minutes=10))
    repo.gap_rows = [
        _Gap(start + timedelta(minutes=5), start + timedelta(minutes=6), 12, "queue_full"),
    ]
    handler = ReadPathHandler(repo)  # type: ignore[arg-type]

    resp = await handler.get_session_timeline(
        GetSessionTimelineRequest(session_id="s-1", scope=scope_every_company(), limit=2),
    )

    assert len(resp.gaps) == 1, "the hole after the last row of the page was not drawn"
    assert repo.gap_calls, "the ledger was never asked"
    asked = repo.gap_calls[-1]
    assert asked["end"] == start + timedelta(minutes=10), (
        "the last page was asked only up to its last ROW, so a gap after it is invisible"
    )
    assert asked["start"] == repo.timeline_entries[0].at, (
        "a page that does not start the session asked back past its own window"
    )
