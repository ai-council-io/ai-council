"""Which clock stamped a window's hook events, and who sent the ones that carried none (AF-194).

Moved out of ``TelemetryRepository`` on 2026-10-21, when naming the senders added a second read
beside the first: the two answer one question for one panel, and the repository class was already
far past the size limits (convention: a class past the limits never grows). Same database, same
session factory — the repository builds this and exposes it as ``hook_clocks``; nothing else here
talks to the store.

Both reads count on the event axis (``occurred_at``), the axis the usage rows and
``count_dropped_events`` use, so every answer on the panel covers one window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.clock import CLOCK_SOURCE_VALUES, ClockSource
from ai_council_telemetry.storage.models import ClientHookEvent


@dataclass(frozen=True)
class ReceiptSenders:
    """The sessions that sent hook events with no clock: the busiest few, and how many in all."""

    sessions: list[tuple[str, int]]
    total: int


def _window_floor(window_days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=max(1, min(window_days, 365)))


class HookClocks:
    """Reads over ``client_hook_event.clock_source``."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def count_sources(
        self,
        *,
        company_id: str | None = None,
        window_days: int = 30,
    ) -> dict[str, int]:
        """How many hook events in the window carried their own clock (AF-194).

        `clock_source` has been written on every hook event since AF-93 and read by
        nothing but the lag histogram, which observes only the `client` rows and so
        cannot report how many rows it skipped. The question the column exists to
        answer — *is what is installed out there still sending a time* — had no
        surface at all, and a hook that stops sending one does not fail: its events
        keep arriving, stamped with our receipt time, and every duration computed
        from them quietly becomes a measurement of our own scheduling.

        ## Three states, and the third is not a small one

        Returned as three counts rather than a ratio, because the denominator is the
        whole argument:

            client      the hook sent a time. Healthy.
            receipt     the hook sent none. THE signal — an install predating AF-93.
            unstamped   NULL: the row predates the columns themselves, so nobody
                        ever asked. Not a measurement, and not a synonym for
                        `receipt` however tempting the arithmetic.

        Measured on the live stand the day this was written: of 14 849 hook events in
        a 30-day window, 9 617 were unstamped, 5 231 client, 1 receipt. Folding
        `unstamped` into `receipt` would have reported 65% of a healthy install's
        hooks as stale; dividing `client` by the total would have reported 35%
        healthy. Only the split says the true thing, which is that one hook out of
        5 232 that were ASKED is running an old build.

        Counted on the event axis (`occurred_at`), the same axis the usage rows and
        `count_dropped_events` use, so all three answers cover one window.
        """
        stmt = (
            select(ClientHookEvent.clock_source, func.count())
            .where(ClientHookEvent.occurred_at >= _window_floor(window_days))
            .group_by(ClientHookEvent.clock_source)
        )
        if company_id:
            stmt = stmt.where(ClientHookEvent.company_id == company_id)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        # Derived from the domain, not from three hand-written keys: a third clock
        # source added to `ClockSource` tomorrow appears here without editing this,
        # and cannot silently land in whichever bucket the `else` happened to be.
        counts = dict.fromkeys(CLOCK_SOURCE_VALUES, 0)
        counts["unstamped"] = 0
        for source, count in rows:
            counts[source or "unstamped"] = int(count or 0)
        return counts

    async def receipt_senders(
        self,
        *,
        company_id: str | None = None,
        window_days: int = 30,
        limit: int = 5,
    ) -> ReceiptSenders:
        """Who sent the hook events that carried no clock of their own.

        The panel used to attach a cause to them — "these hooks predate the change, reinstall" —
        that nothing measured. On 2026-10-21 all 213 such events of the window came from the
        release gate's smoke leg (`smoke-feed-*`), which posted without `occurred_at_ms`; the
        advice was wrong for every one. A session id tells an old install from a script, so the
        reader gets ids instead of a guess. Same window, axis and tenant as :meth:`count_sources`.
        """
        filters = [
            ClientHookEvent.occurred_at >= _window_floor(window_days),
            ClientHookEvent.clock_source == ClockSource.RECEIPT.value,
        ]
        if company_id:
            filters.append(ClientHookEvent.company_id == company_id)
        events = func.count().label("events")
        busiest = (
            select(ClientHookEvent.session_id, events).where(*filters)
            .group_by(ClientHookEvent.session_id)
            .order_by(events.desc(), ClientHookEvent.session_id).limit(limit)
        )
        senders = select(func.count(func.distinct(ClientHookEvent.session_id))).where(*filters)
        async with self._session_factory() as session:
            top = (await session.execute(busiest)).all()
            total = (await session.execute(senders)).scalar_one()
        return ReceiptSenders([(str(r.session_id), int(r.events)) for r in top], int(total or 0))
