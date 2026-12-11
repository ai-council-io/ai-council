"""How a ticket listing is read — one loop for every provider (ADR-174).

What it does NOT do: fetch anything itself, or know what a provider's page looks like.
An adapter hands it one function — "the page of items updated at or after this instant"
— and gets back the tickets and how far it read. And it cannot get past a SLOT (below)
holding more items than one call reads: that is refused with its cause, never re-read
silently on every sweep for good.

**A slot is the tracker's resolution.** Redmine and GitHub compare ``updated`` to the
second; Jira's JQL compares it to the MINUTE, so a page asked for 10:15:30 starts at
10:15:00. Every rule below is a rule about slots — one second, or one minute — and an
adapter names its resolution; read in one-second windows, a minute-resolution tracker
floors each next window back to the minute it was in and repeats the same first page.

**Windows, not page numbers.** A listing sorted by ``updated_on`` is a MOVING order: an
issue commented on while the listing is being read jumps to the end, and with page
numbers every item behind it shifts one place left — so one item falls between two pages
and is never seen, while the cursor moves past it. Each next request therefore starts at
the last item read (``since`` inclusive, floored by the tracker to its slot), and what the
slot repeats is dropped by id. Only when a whole page sits in one slot does the window stay
and the page number step within it.

**Where a bounded listing stops.** ``limit`` tickets, then every further ticket in the
last one's slot — a caller's cursor is read back by the tracker at the slot's start, so
stopping inside it would leave tickets of that slot unread behind the cursor. Tickets in
the ``since`` slot itself do not count: the inclusive cursor lists them again every sweep,
so a group larger than ``limit`` in that slot would otherwise hold the cursor there forever.

**A slot one call cannot read through.** When ``max_pages`` pages all fall in the slot the
listing started in, the next call starts in that slot again and reads the same pages — a
bulk edit of more Jira issues in one minute than one call reads is that. It is refused
(:class:`~ticketing_service.adapter.TicketSourceError`, ``UNREACHABLE``) naming the slot,
and the binding's import horizon moved past the slot is what lets the source on.

Items that are not tickets (a GitHub listing carries pull requests) still move
``scanned_through``, so a caller can step over a run of them that holds no ticket at all.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from ticketing_service.adapter import (
    STATUS_UNREACHABLE,
    TicketListing,
    TicketSourceError,
    TicketSummary,
)


@dataclass(frozen=True, slots=True)
class ListedItem:
    """One entry of a provider's listing page.

    ``key`` identifies it across windows (the issue id or number); ``summary`` is ``None``
    for an entry that is not a ticket.
    """

    key: str
    updated_on: datetime
    summary: TicketSummary | None


@dataclass(frozen=True, slots=True)
class ListingShape:
    """How one tracker's listing is paged — constants of the provider, not of a call.

    ``page_size`` is what one page holds (a shorter page is the listing's end); ``max_pages``
    bounds the requests of one call whatever the listing holds; ``resolution`` is the slot,
    in seconds, the tracker compares ``updated`` at: 1 for Redmine and GitHub, 60 for Jira.
    """

    page_size: int
    max_pages: int
    resolution: int = 1


#: ``(window, page) -> items``: the page-th page of what was updated at or after
#: ``window`` (``None`` = from the beginning), ``updated_on`` ascending — the window as the
#: tracker resolves it, which for a minute-resolution tracker is the start of its minute.
PageReader = Callable[[datetime | None, int], Awaitable[list[ListedItem]]]


class _Slots:
    """Moments as the tracker compares them: one slot is ``resolution`` seconds."""

    def __init__(self, resolution: int) -> None:
        if resolution < 1:
            raise ValueError(f"a listing resolution is at least one second, not {resolution}")
        self.resolution = resolution

    def of(self, moment: datetime) -> int:
        return int(moment.timestamp()) // self.resolution


class _Bound:
    """The stopping rule, fed one item at a time in listing order."""

    def __init__(self, *, limit: int, since: datetime | None, slots: _Slots) -> None:
        self._limit = limit
        self._slots = slots
        self._since = slots.of(since) if since is not None else None
        self._counted = 0
        self._last_ticket: int | None = None
        self._seen: set[str] = set()
        self.tickets: list[TicketSummary] = []
        self.scanned_from: datetime | None = None
        self.scanned_through: datetime | None = None

    def complete_before(self, updated_on: datetime) -> bool:
        """Is the listing complete, and ``updated_on`` beyond it?"""
        return (
            self._limit > 0
            and self._counted >= self._limit
            and self._slots.of(updated_on) != self._last_ticket
        )

    def feed(self, items: list[ListedItem]) -> bool:
        """Take one page in listing order, dropping what a repeated slot lists again by key;
        ``True`` once the listing is complete."""
        for item in items:
            if item.key in self._seen:
                continue
            if self.complete_before(item.updated_on):
                return True
            self._seen.add(item.key)
            self.take(item)
        return False

    def listing(self) -> TicketListing:
        return TicketListing(self.tickets, self.scanned_through)

    def take(self, item: ListedItem) -> None:
        if self.scanned_from is None:
            self.scanned_from = item.updated_on
        self.scanned_through = item.updated_on
        if item.summary is None:
            return
        self.tickets.append(item.summary)
        slot = self._slots.of(item.updated_on)
        self._last_ticket = slot
        if self._since is None or slot > self._since:
            self._counted += 1


async def read_listing(
    read_page: PageReader, *, since: datetime | None, limit: int, shape: ListingShape,
) -> TicketListing:
    """Read a provider's listing from ``since`` under the rules in the module docstring.

    A listing cut at ``shape.max_pages`` says how far it got through ``scanned_through``, and
    the next call goes on from there — unless the cut fell inside the slot it started in,
    which is refused.
    """
    slots = _Slots(shape.resolution)
    bound = _Bound(limit=limit, since=since, slots=slots)
    window, page = since, 1
    for _ in range(shape.max_pages):
        items = await read_page(window, page)
        if bound.feed(items) or len(items) < shape.page_size:
            return bound.listing()
        window, page = _next_window(window, page, items[-1].updated_on, slots)
    _refuse_a_slot_no_call_gets_past(
        since or bound.scanned_from, bound.scanned_through, slots,
        read=shape.max_pages * shape.page_size,
    )
    return bound.listing()


def _next_window(
    window: datetime | None, page: int, last: datetime, slots: _Slots,
) -> tuple[datetime | None, int]:
    """The next request after a full page: the next page of a window whose slot the page did
    not leave, else a new window at the page's last item."""
    if window is not None and slots.of(last) == slots.of(window):
        return window, page + 1
    return last, 1


def _refuse_a_slot_no_call_gets_past(
    start: datetime | None, scanned_through: datetime | None, slots: _Slots, *, read: int,
) -> None:
    """Raise when a listing that used its whole page budget ended in the slot it started in.

    ``start`` is ``since``, or the first item read when the listing started from nothing.
    The next call would start in that slot again and read the same pages; the cursor could
    never move.
    """
    if start is None or scanned_through is None:
        return
    if slots.of(scanned_through) != slots.of(start):
        return
    unit = {1: "second", 60: "minute"}.get(slots.resolution, f"{slots.resolution}-second window")
    shape = "%Y-%m-%d %H:%M UTC" if slots.resolution % 60 == 0 else "%Y-%m-%d %H:%M:%S UTC"
    begins = datetime.fromtimestamp(slots.of(start) * slots.resolution, UTC)
    raise TicketSourceError(
        STATUS_UNREACHABLE,
        f"The tracker holds more than {read} entries changed within one {unit} "
        f"({begins.strftime(shape)}) — more than one sweep reads, so the sweep cannot move "
        f"past that {unit} and would read the same {read} again every time (a bulk edit "
        "does this). Move the binding's import horizon past it (Tickets → Manage sources); "
        "tickets changed in that window are then read when they change again.",
    )
