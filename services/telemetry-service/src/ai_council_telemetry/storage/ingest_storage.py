"""What arrives: MCP tool calls and client hook events written, and the gaps a sender reports it
lost, kept as intervals a reader can place against its own span.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from sqlalchemy import (
    cast,
    func,
    insert,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.storage.common import _TRANSIENT_DB_ERRORS
from ai_council_telemetry.storage.models import (
    AgentSession,
    ClientHookEvent,
    IngestGap,
    McpToolCall,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestGapRow:
    """One recorded gap, as an INTERVAL a caller can place against its own span.

    `first_at` / `last_at` are the EVENT times of what was lost, already resolved
    against `reported_at` for a gap whose events were never stamped — so a caller
    never has to know that fallback exists, and cannot forget it.
    """

    first_at: datetime
    last_at: datetime
    event_count: int
    reason: str


def gap_overlaps(
    gap: IngestGapRow,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> bool:
    """Does this gap touch that range — the Python twin of `gaps_overlapping`'s WHERE.

    Two predicates answering one question drift apart silently, and both keep
    returning plausible numbers while they do. This one exists because
    `list_active_sessions` reads the ledger ONCE for a whole page and then places
    each session's own span against it in Python: the SQL cannot do that half, and
    a second hand-written comparison there would be the second predicate.

    They are held together from the outside rather than by intention:
    `test_the_sql_filter_and_the_python_twin_agree` drives both over the same table
    of cases against a real database, so a change to either that does not reach the
    other fails.

    An omitted bound is unbounded on that side, never "now" — the same reading as in
    `count_dropped_events_in_range`, and for the same reason.
    """
    if start is not None and gap.last_at < start:
        return False
    return not (end is not None and gap.first_at > end)


class IngestStorage:
    """The ingest writes and the ingest-gap ledger, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def insert_mcp_tool_calls_batch(
        self,
        events: Iterable[dict[str, Any]],
    ) -> int:
        """Bulk-insert MCP tool call events.

        Each event must be a dict matching ``McpToolCall`` column names.
        Returns the number of inserted rows.
        """
        rows = list(events)
        if not rows:
            return 0
        async with self._session_factory() as session:
            # ON CONFLICT DO NOTHING against the producer's idempotency key (AF-94).
            # The dispatcher retries a failed flush now, so a call that timed out
            # AFTER committing would otherwise be counted twice — silent duplication
            # in place of silent loss, which for a measurement instrument is not an
            # improvement. Rows without a key (older producer) never collide, because
            # NULLs are distinct in a unique index, so they keep the old behaviour.
            await session.execute(
                pg_insert(McpToolCall)
                .values(rows)
                .on_conflict_do_nothing(
                    index_elements=["event_id", "started_at"],
                ),
            )
            await session.commit()
        logger.debug("Inserted %d mcp_tool_call rows", len(rows))
        return len(rows)

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def record_ingest_gaps(self, gaps: Iterable[dict[str, Any]]) -> int:
        """Persist what a producer reported losing (AF-94).

        Append-only and never deduplicated: the producer clears a gap only once this
        call has succeeded, so a retry after a partial failure would rather write the
        same gap twice than lose it. Double-counting overstates the loss; dropping it
        restores exactly the silence this table exists to end, and between those two
        errors only one is safe.
        """
        rows = list(gaps)
        if not rows:
            return 0
        async with self._session_factory() as session:
            await session.execute(insert(IngestGap), rows)
            await session.commit()
        logger.info(
            "Recorded %d ingest gap(s), %d event(s) lost",
            len(rows),
            sum(int(row.get("event_count") or 0) for row in rows),
        )
        return len(rows)

    async def count_dropped_events(
        self,
        *,
        company_id: str | None = None,
        window_days: int = 30,
    ) -> int:
        """Events known lost over the same window the usage numbers cover.

        The trailing-window shape of `count_dropped_events_in_range`, expressed through
        it rather than beside it: a second SQL predicate answering the same question is
        how the two start disagreeing, and the disagreement would be invisible because
        both would return a plausible number.
        """
        window_days = max(1, min(window_days, 365))
        return await self.count_dropped_events_in_range(
            company_id=company_id,
            start=datetime.now(UTC) - timedelta(days=window_days),
        )

    async def gaps_overlapping(
        self,
        *,
        company_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[IngestGapRow]:
        """The gaps whose interval touches this range, oldest first.

        The INTERVALS, not their total, because two surfaces have to PLACE the loss
        rather than sum it. `get_session_timeline` shows a break where it happened, and
        a number in a corner cannot say where; `list_active_sessions` intersects each
        session's own span, where a company-wide total would be the wrong figure on a
        per-session row.

        Fetched once and intersected per session in Python rather than queried per
        session: `IngestGap` is a handful of rows a year by construction — its own model
        says so — so N sessions cost one query, not N.

        Ordered by when the loss BEGAN, so a caller laying gaps alongside a time-ordered
        feed can walk both in one pass.

        Bounds and the NULL fallback behave exactly as in `count_dropped_events_in_range`,
        because that method is now this one summed.
        """
        gap_first = func.coalesce(IngestGap.first_at, IngestGap.reported_at)
        gap_last = func.coalesce(IngestGap.last_at, IngestGap.reported_at)
        async with self._session_factory() as session:
            stmt = select(
                gap_first.label("first_at"),
                gap_last.label("last_at"),
                IngestGap.event_count,
                IngestGap.reason,
            ).order_by(gap_first)
            if start is not None:
                stmt = stmt.where(gap_last >= start)
            if end is not None:
                stmt = stmt.where(gap_first <= end)
            if company_id:
                stmt = stmt.where(IngestGap.company_id == company_id)
            rows = (await session.execute(stmt)).all()
        return [
            IngestGapRow(
                first_at=r.first_at,
                last_at=r.last_at,
                event_count=int(r.event_count or 0),
                reason=str(r.reason or ""),
            )
            for r in rows
        ]

    async def count_dropped_events_in_range(
        self,
        *,
        company_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> int:
        """Events known lost inside an arbitrary range — an OVERLAP, not a containment.

        A gap is an INTERVAL (`first_at`..`last_at`), and the question every reader has
        is whether it touches the window they are looking at — which is what the model's
        own docstring says those columns exist for. Containment is the natural way to
        write this and it is wrong in one direction only: a gap that began before the
        window and ended inside it is dropped, so the answer under-reports loss and the
        window reads healthier than it was.

        Either bound may be omitted, and each omission means "unbounded on that side"
        rather than "now": the funnel's range comes from its request and is routinely
        open at one end. With both omitted the answer covers every gap on record.

        A gap whose events were never stamped has NULL on both columns and falls back to
        `reported_at`. Leaving it out would answer "nothing was lost" from a row that
        exists precisely to say otherwise.
        """
        rows = await self.gaps_overlapping(
            company_id=company_id, start=start, end=end,
        )
        return sum(r.event_count for r in rows)

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def insert_client_hook_event(
        self,
        *,
        session_id: str,
        event_type: str,
        occurred_at: datetime,
        received_at: datetime | None = None,
        clock_source: str | None = None,
        user_id: str | None = None,
        company_id: str | None = None,
        user_name: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Append a single client hook event and bump the session's
        ``last_activity_at`` watermark.

        ``received_at`` / ``clock_source`` record which clock ``occurred_at`` came from
        (AF-93). They default to ``None`` — "this writer did not say" — rather than to
        the server clock, because a default that invents a value is how the two axes
        got mixed in the first place.

        Hook events are activity signals just like HEARTBEATs.  Without this
        bump, ``list_active_sessions`` filters out file_edit events that
        arrive between heartbeats (its WHERE clause caps ``occurred_at`` at
        ``last_activity_at``), making ``edited_files_count`` permanently zero
        on otherwise healthy sessions.

        The conditional ``WHERE last_activity_at < occurred_at`` keeps the
        watermark monotonic — late-arriving events out of order do not move
        it backwards.
        """
        async with self._session_factory() as session:
            session.add(
                ClientHookEvent(
                    session_id=session_id,
                    event_type=event_type,
                    occurred_at=occurred_at,
                    received_at=received_at,
                    clock_source=clock_source,
                    user_id=user_id,
                    company_id=company_id,
                    payload=payload,
                ),
            )
            await session.execute(
                update(AgentSession)
                .where(
                    AgentSession.session_id == session_id,
                    AgentSession.last_activity_at < occurred_at,
                )
                .values(last_activity_at=occurred_at),
            )
            # Fill an identity the session was born without.
            #
            # A session is named at SESSION_START and never again, so one that
            # was already running when a deploy taught us to send the name stays
            # anonymous for the rest of its life — while every event it goes on
            # sending carries that very name. Measured 2026-08-19: a session
            # started twelve minutes before the fix kept emitting `file_edit`
            # with user and company set for another forty, and the row it
            # belonged to still read "unknown". Receiving the answer and
            # discarding it is worse than never having had it.
            #
            # COALESCE, so this only ever FILLS: an identity already recorded is
            # never rewritten by a later event, and the statement is idempotent
            # once the row is whole. Deliberately not gated on the watermark
            # above — an out-of-order event still knows who sent it.
            if user_id or company_id or user_name:
                await session.execute(
                    update(AgentSession)
                    .where(AgentSession.session_id == session_id)
                    .values(
                        # The cast is required, not decorative: these columns are
                        # UUID and a bound str binds as VARCHAR, which Postgres
                        # refuses to match inside COALESCE
                        # (DatatypeMismatchError). Caught by the integration
                        # test — no fake repository can see it.
                        user_id=func.coalesce(
                            AgentSession.user_id,
                            cast(literal(user_id), UUID(as_uuid=False)),
                        ),
                        company_id=func.coalesce(
                            AgentSession.company_id,
                            cast(literal(company_id), UUID(as_uuid=False)),
                        ),
                        user_name=func.coalesce(
                            AgentSession.user_name, user_name,
                        ),
                    ),
                )
            await session.commit()
