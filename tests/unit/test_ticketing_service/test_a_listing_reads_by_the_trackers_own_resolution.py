"""A listing reads in windows of the TRACKER's resolution, not always of one second (ADR-174).

`ticketing_service.listing` steps through a listing "updated at or after this instant" — windows,
not page numbers, because an order by `updated` moves while it is read. Redmine and GitHub answer
that question to the second. Jira does not: JQL compares `updated` to the MINUTE, so a page asked
for 10:15:30 starts at 10:15:00. With one-second windows such a reader repeats itself — the window
moves to the last item read, the tracker floors it back to the same minute, and a minute holding
more than a page is read from its first page again and again.

The tracker below is that reader: it floors the window to its resolution and pages within it.
Every rule of the listing is asked again at minute resolution — the window steps by page inside a
slot, a slot that `since` falls in does not count toward the limit, the limit keeps the last slot
whole — and the one case no window can get past, a slot holding more than one call reads, is
refused with its cause rather than re-read on every sweep for good.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from ticketing_service.adapter import STATUS_UNREACHABLE, TicketSourceError, TicketSummary
from ticketing_service.listing import ListedItem, ListingShape, read_listing

MINUTE = 60
PAGE = 3
T0 = datetime(2026, 10, 22, 10, 15, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _item(key: str, seconds: int) -> ListedItem:
    updated = _at(seconds)
    return ListedItem(key=key, updated_on=updated, summary=TicketSummary(
        external_id=key, subject=key, status="Open", tracker="Task",
        fingerprint=f"rev:{updated.isoformat()}", updated_on=updated, web_url="",
    ))


@dataclass
class MinuteTracker:
    """A tracker that, like JQL, compares `updated` to the minute: `(window, page)` answers the
    page-th page of what changed at or after the window's MINUTE, oldest first."""

    items: list[ListedItem]
    resolution: int = MINUTE
    asked: int = 0

    async def __call__(self, window: datetime | None, page: int) -> list[ListedItem]:
        self.asked += 1
        floor = None if window is None else int(window.timestamp()) // self.resolution * self.resolution
        rows = sorted(
            (i for i in self.items if floor is None or i.updated_on.timestamp() >= floor),
            key=lambda i: (i.updated_on, i.key),
        )
        return rows[(page - 1) * PAGE: page * PAGE]


def _keys(tickets: list[TicketSummary]) -> list[str]:
    return [t.external_id for t in tickets]


async def test_a_minute_holding_more_than_a_page_is_read_page_by_page() -> None:
    # Seven changes in one minute, pages of three: at one-second windows the listing would ask
    # for 10:15:25 after the first page, the tracker would answer from 10:15:00 again, and the
    # minute's later pages would never be reached.
    tracker = MinuteTracker([_item(f"P-{n}", 5 * n) for n in range(1, 8)])
    listing = await read_listing(
        tracker, since=None, limit=0, shape=ListingShape(PAGE, 20, resolution=MINUTE),
    )
    assert _keys(listing.tickets) == [f"P-{n}" for n in range(1, 8)]
    assert listing.scanned_through == _at(35)


async def test_the_listing_walks_from_minute_to_minute() -> None:
    tracker = MinuteTracker([
        _item("P-1", 10), _item("P-2", 20), _item("P-3", 70), _item("P-4", 80),
        _item("P-5", 130), _item("P-6", 200),
    ])
    listing = await read_listing(
        tracker, since=None, limit=0, shape=ListingShape(PAGE, 20, resolution=MINUTE),
    )
    assert _keys(listing.tickets) == ["P-1", "P-2", "P-3", "P-4", "P-5", "P-6"]


async def test_changes_in_the_cursor_s_minute_do_not_count_toward_the_limit() -> None:
    # The cursor sits at 10:15:40; the tracker lists the whole of 10:15 again every sweep. Were
    # those counted, a minute larger than the limit would hold the cursor there forever.
    tracker = MinuteTracker([
        _item("P-1", 10), _item("P-2", 20), _item("P-3", 40), _item("P-4", 50),
        _item("P-5", 70), _item("P-6", 130),
    ])
    listing = await read_listing(
        tracker, since=_at(40), limit=1, shape=ListingShape(PAGE, 20, resolution=MINUTE),
    )
    assert _keys(listing.tickets) == ["P-1", "P-2", "P-3", "P-4", "P-5"]


async def test_the_limit_keeps_the_last_minute_whole() -> None:
    # A cursor inside a minute would be floored back to its start by the next sweep, so stopping
    # inside one costs a re-read; the listing stops at the minute's end.
    tracker = MinuteTracker([
        _item("P-1", 70), _item("P-2", 75), _item("P-3", 110), _item("P-4", 150),
    ])
    listing = await read_listing(
        tracker, since=None, limit=1, shape=ListingShape(PAGE, 20, resolution=MINUTE),
    )
    assert _keys(listing.tickets) == ["P-1", "P-2", "P-3"]


async def test_a_second_resolution_tracker_reads_as_it_always_did() -> None:
    # The control: one-second resolution is Redmine's and GitHub's, and their listings must not
    # move. The same reader at resolution 1 floors nothing.
    tracker = MinuteTracker(
        [_item(f"P-{n}", n) for n in range(1, 8)], resolution=1,
    )
    listing = await read_listing(tracker, since=None, limit=0, shape=ListingShape(PAGE, 20))
    assert _keys(listing.tickets) == [f"P-{n}" for n in range(1, 8)]


async def test_a_minute_no_call_can_read_through_is_refused_with_its_cause() -> None:
    # A bulk edit touches more issues in one minute than one call reads (2 pages of 3 here). The
    # next sweep's window is floored back to that minute and reads the same pages — every sweep,
    # for good. The listing says so instead, naming the minute and what moves the source past it.
    tracker = MinuteTracker([_item(f"P-{n}", n) for n in range(1, 11)])
    with pytest.raises(TicketSourceError) as raised:
        await read_listing(
            tracker, since=_at(3), limit=0, shape=ListingShape(PAGE, 2, resolution=MINUTE),
        )
    assert raised.value.status == STATUS_UNREACHABLE
    message = raised.value.message
    assert "2026-10-22 10:15 UTC" in message
    assert "more than 6" in message
    assert "import horizon" in message


async def test_a_full_minute_the_call_did_get_past_is_not_refused() -> None:
    # Control for the refusal: the same budget, but the listing leaves the cursor's minute — the
    # next sweep starts further on, so there is nothing to refuse.
    tracker = MinuteTracker([_item(f"P-{n}", n) for n in range(1, 4)] + [
        _item(f"Q-{n}", 60 + n) for n in range(1, 11)
    ])
    listing = await read_listing(
        tracker, since=_at(1), limit=0, shape=ListingShape(PAGE, 2, resolution=MINUTE),
    )
    assert listing.scanned_through is not None
    assert listing.scanned_through >= _at(60)
