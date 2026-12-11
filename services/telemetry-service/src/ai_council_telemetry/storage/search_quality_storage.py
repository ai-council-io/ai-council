"""The search-quality aggregate: the daily reconcile of search follow-ups and the per-tool quality
read over it.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from sqlalchemy import (
    delete,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.storage.day_ledger_storage import DayLedgerStorage, _utc_day
from ai_council_telemetry.storage.followup import (
    FOLLOWUP_WINDOW_SECONDS,
    SearchEvent,
    detect_followups,
    entries_from_fingerprint,
    summarise_pairs,
)
from ai_council_telemetry.storage.models import (
    McpToolCall,
    SearchFollowupDaily,
    SearchQualityDaily,
    SearchQualityDay,
)
from ai_council_telemetry.storage.rollup import (
    MAX_DAYS_PER_PASS,
    RECONCILE_HORIZON_DAYS,
    SEARCH_VERIFY_SLICE,
    DayFingerprint,
    LedgerDay,
    horizon_floor,
    select_due_days,
)

logger = logging.getLogger(__name__)


@dataclass
class SearchQualityRow:
    """Per-tool search quality over a window, as the read path returns it.

    Mutable because `followed_up` is filled in from the pair matrix after the fact —
    deriving it there rather than storing it twice is what keeps the per-tool total and
    the matrix from ever disagreeing about the same window.
    """

    tool_name: str
    eligible_searches: int
    empty_searches: int
    unmeasurable_searches: int
    followed_up: int


@dataclass(frozen=True)
class FollowupPairAggregate:
    """One cell of the follow-up matrix over a window."""

    first_tool: str
    second_tool: str
    followups: int
    disjoint_true: int
    disjoint_false: int
    disjoint_unknown: int


class SearchQualityStorage(DayLedgerStorage):
    """The search-quality day reconcile and its read, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def _reconcile_one_day(
        self, session: AsyncSession, day: date,
    ) -> dict[str, int]:
        """Recompute one day's follow-up rows from raw events, replacing what is there.

        Reads a ``FOLLOWUP_WINDOW_SECONDS`` tail past midnight so a pair that straddles
        the boundary is still seen, and tells the detector to attribute only what began
        inside the day — otherwise the tail would be counted twice, once for each day.

        Rows are NOT pre-filtered by tool name, and that is load-bearing rather than
        lazy. The detector pairs CONSECUTIVE calls in a session and then rejects the
        pair if either side is a fetch, so `list_knowledge -> get_knowledge ->
        list_knowledge` is correctly no follow-up at all. Filtering the fetch out in SQL
        would make the two searches adjacent and manufacture one — reinstating, through
        the back door, exactly the reading-pattern that AM-4.1 measured and excluded.
        """
        start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        end = start + timedelta(days=1)
        rows = (
            await session.execute(
                select(
                    McpToolCall.id,
                    McpToolCall.session_id,
                    McpToolCall.tool_name,
                    McpToolCall.client_name,
                    McpToolCall.started_at,
                    McpToolCall.args_hash,
                    McpToolCall.result_fingerprint,
                    McpToolCall.delivered_knowledge,
                    McpToolCall.company_id,
                )
                .where(
                    McpToolCall.started_at >= start,
                    McpToolCall.started_at
                    < end + timedelta(seconds=FOLLOWUP_WINDOW_SECONDS),
                )
                .order_by(McpToolCall.started_at),
            )
        ).all()

        # Detected per tenant, not once over everything. A session belongs to one
        # company, so this changes no ordinary result — but if two ever did interleave,
        # splitting them is the conservative answer: one tenant's search must never be
        # read as a follow-up to another's.
        by_company: dict[str | None, list[SearchEvent]] = {}
        for row in rows:
            by_company.setdefault(row.company_id, []).append(
                SearchEvent(
                    session_id=row.session_id,
                    tool_name=row.tool_name,
                    client_name=row.client_name or "",
                    started_at=row.started_at,
                    args_hash=row.args_hash or "",
                    result_entries=entries_from_fingerprint(row.result_fingerprint),
                    delivered=list(row.delivered_knowledge or []),
                ),
            )
        reports = {
            company: detect_followups(
                events, counts_from=start, counts_until=end,
            )
            for company, events in by_company.items()
        }

        # Replace, never increment. Re-running is then a no-op by construction, with no
        # watermark arithmetic to get wrong and no settle window to tune — the two
        # defects the audit found in the `knowledge_access` rollup (AF-15, AF-16).
        computed_at = datetime.now(UTC)
        await session.execute(
            delete(SearchQualityDaily).where(SearchQualityDaily.day == day),
        )
        await session.execute(
            delete(SearchFollowupDaily).where(SearchFollowupDaily.day == day),
        )

        quality_rows: list[dict[str, Any]] = []
        followup_rows: list[dict[str, Any]] = []
        for company, report in reports.items():
            tools = (
                set(report.eligible_by_tool)
                | set(report.empty_by_tool)
                | set(report.unmeasurable_by_tool)
            )
            quality_rows += [
                {
                    "day": day,
                    "company_id": company,
                    "tool_name": tool,
                    "eligible_searches": report.eligible_by_tool.get(tool, 0),
                    "empty_searches": report.empty_by_tool.get(tool, 0),
                    "unmeasurable_searches": report.unmeasurable_by_tool.get(tool, 0),
                    "computed_at": computed_at,
                }
                for tool in sorted(tools)
            ]
            followup_rows += [
                {
                    "day": day,
                    "company_id": company,
                    "first_tool": first,
                    "second_tool": second,
                    "computed_at": computed_at,
                    **cell,
                }
                for (first, second), cell in sorted(
                    summarise_pairs(report.pairs).items(),
                )
            ]
        if quality_rows:
            await session.execute(insert(SearchQualityDaily), quality_rows)
        if followup_rows:
            await session.execute(insert(SearchFollowupDaily), followup_rows)

        # The ledger row, written even for a day that produced nothing — the same rule
        # the sibling aggregate learned: without it a barren day looks un-reconciled
        # forever and is revisited on every pass ("barren days are immortal").
        #
        # Fingerprinted over the rows this reconcile actually READ, minus the trailing
        # window: those belong to the next day and are fingerprinted there. A
        # fingerprint over a different set than the reconcile consumes is a fingerprint
        # that can agree while the input has moved.
        own_day = [r for r in rows if r.started_at < end]
        await session.execute(
            pg_insert(SearchQualityDay)
            .values(
                day=day,
                tool_rows=len(own_day),
                tool_id_sum=sum(r.id for r in own_day),
                computed_at=computed_at,
                verified_at=computed_at,
            )
            .on_conflict_do_update(
                index_elements=[SearchQualityDay.day],
                set_={
                    "tool_rows": len(own_day),
                    "tool_id_sum": sum(r.id for r in own_day),
                    "computed_at": computed_at,
                    "verified_at": computed_at,
                },
            ),
        )

        return {
            "pairs": sum(len(r.pairs) for r in reports.values()),
            "eligible": sum(r.eligible for r in reports.values()),
            "empty": sum(r.empty for r in reports.values()),
            "unmeasurable": sum(r.unmeasurable for r in reports.values()),
        }

    @circuit_breaker("telemetry_db")
    @retry_with_backoff(max_attempts=3)
    async def rollup_search_followups(
        self,
        *,
        horizon_days: int = RECONCILE_HORIZON_DAYS,
        max_days: int = MAX_DAYS_PER_PASS,
        verify_slice: int = SEARCH_VERIFY_SLICE,
    ) -> dict[str, Any]:
        """Reconcile the search-quality aggregate with the raw events still present.

        Reconciliation, not accumulation: each day is recomputed from scratch and its
        rows replaced, so a re-run cannot double-count and a missed run cannot lose
        anything that raw events still cover. A day whose partition has been dropped
        keeps the row it was last given — frozen, which is the whole reason the
        aggregate exists.

        ## Which days, and why this stopped being a guess (AF-90)

        It used to take "today and yesterday" plus any day with no aggregate row. Both
        halves were wrong in ways that do not announce themselves:

        * "today and yesterday" is a GUESS about how late an event can be — the same
          guess that cost the sibling aggregate AF-15/AF-16. A row inserted today with
          a `started_at` from last week was invisible to it forever;
        * `date(started_at)` follows the session's `TimeZone` while every day boundary
          here is built in UTC, so on an instance not running UTC the two disagree.

        Now it shares `select_due_days` with `knowledge_access`: a day is due when its
        raw fingerprint stops matching the ledger, plus a rotating audit slice that
        recomputes days whose fingerprints agree — which is what makes a divergence in
        the aggregate itself heal on its own (AF-116).

        ## The neighbour rule

        A day's pairs read `FOLLOWUP_WINDOW_SECONDS` past its own midnight, so the
        first three minutes of day D belong to D-1's result as well. A change on D
        therefore makes D-1 due too. Without this a search at 00:01 would be counted
        as a follow-up for D and never for D-1, and nothing would ever revisit it.
        """
        horizon_days = max(1, min(horizon_days, 3650))
        today = datetime.now(UTC).date()
        floor = horizon_floor(today, horizon_days)
        floor_dt = datetime.combine(floor, datetime.min.time(), tzinfo=UTC)

        async with self._session_factory() as session:
            raw = await self._search_raw_fingerprints(session, floor_dt)
            ledger = {
                row.day: LedgerDay(
                    fingerprint=DayFingerprint(
                        tool_rows=row.tool_rows,
                        tool_id_sum=int(row.tool_id_sum),
                    ),
                    verified_at=row.verified_at,
                )
                for row in (
                    await session.execute(
                        select(
                            SearchQualityDay.day,
                            SearchQualityDay.tool_rows,
                            SearchQualityDay.tool_id_sum,
                            SearchQualityDay.verified_at,
                        ),
                    )
                ).all()
            }

        plan = select_due_days(
            raw=raw,
            ledger=ledger,
            floor=floor,
            max_days=max_days,
            verify_slice=verify_slice,
        )

        # The neighbour rule — see the docstring. Kept out of `select_due_days` because
        # it is a property of THIS aggregate's window, not of day ledgers in general.
        already = set(plan.all_days)
        neighbours = sorted(
            day
            for day in {d - timedelta(days=1) for d in plan.due}
            if day >= floor and day in raw and day not in already
        )

        await self._stamp_frozen_days(SearchQualityDay, plan)

        totals = {"pairs": 0, "eligible": 0, "empty": 0, "unmeasurable": 0}
        days = [*plan.due, *neighbours, *plan.verify]
        for day in days:
            # One transaction per day, like the sibling: a day is the unit of progress,
            # and a pass that runs out of budget must leave the days it finished behind
            # rather than rolling all of them back.
            async with self._session_factory() as session, session.begin():
                result = await self._reconcile_one_day(session, day)
            for key, value in result.items():
                totals[key] += value

        if plan.frozen_no_raw or plan.frozen_below_horizon or plan.deferred:
            # Never silently: a bounded sweep that says nothing reads as a total one.
            logger.info(
                "search-followup rollup: %d day(s) frozen (raw events gone), "
                "%d beyond the %d-day horizon, %d deferred to the next pass",
                len(plan.frozen_no_raw), len(plan.frozen_below_horizon), horizon_days,
                plan.deferred,
            )
        return {
            "days_reconciled": len(plan.due) + len(neighbours),
            "days_verified": len(plan.verify),
            "days_frozen_no_raw": len(plan.frozen_no_raw),
            "days_below_horizon": len(plan.frozen_below_horizon),
            **totals,
        }

    async def _search_raw_fingerprints(
        self, session: AsyncSession, floor: datetime,
    ) -> dict[date, DayFingerprint]:
        """What each day of raw agent calls looks like right now.

        One source, so one pair. Filtered by CLIENT and not by tool, because the
        reconcile reads the day unfiltered by tool on purpose: a non-query call between
        two searches breaks their adjacency, so it is part of the input even though it
        can never be a pair itself. A fingerprint over a narrower set than the reconcile
        consumes would agree while the input had moved.

        `_utc_day`, not `func.date`: the latter follows the session's `TimeZone` while
        every boundary here is built in UTC (AF-15's mechanism, in another place).
        """
        day_expr = _utc_day(McpToolCall.started_at).label("day")
        return {
            row.day: DayFingerprint(
                tool_rows=int(row.rows), tool_id_sum=int(row.id_sum),
            )
            for row in (
                await session.execute(
                    select(
                        day_expr,
                        func.count().label("rows"),
                        func.coalesce(func.sum(McpToolCall.id), 0).label("id_sum"),
                    )
                    .where(
                        McpToolCall.started_at >= floor,
                    )
                    .group_by(day_expr),
                )
            ).all()
        }

    async def get_search_quality(
        self,
        *,
        company_id: str | None = None,
        window_days: int = 30,
    ) -> tuple[dict[str, SearchQualityRow], list[FollowupPairAggregate], int]:
        """Per-tool search quality, the follow-up matrix, and how much is frozen.

        Company-scoped only, never project-scoped: a follow-up joins two calls in one
        SESSION, and a session is not owned by a project. The caller refuses the request
        rather than passing a project filter down — see `followups_included`.

        ``company_id=None`` means no filter, the same rule every other read path
        here follows — and since ADR-065 it can only come from a scope that said
        ``all_companies`` out loud (ADR-041 phase 7.4).

        The third element is the count of days that can no longer be recomputed
        because their raw events are gone (AF-192). `_stamp_frozen_days` has marked
        them on THIS aggregate for as long as it has on the sibling; the sibling
        reported the number where it is read and this one reported it nowhere, so a
        reader comparing two windows had no way to tell that one had stopped being
        updated. Counted here, in the same session, over the ledger — at most
        `RECONCILE_HORIZON_DAYS` rows, so a panel may ask on every load.
        """
        window_days = max(1, min(window_days, 365))
        floor = (datetime.now(UTC) - timedelta(days=window_days)).date()
        async with self._session_factory() as session:
            quality_stmt = (
                select(
                    SearchQualityDaily.tool_name,
                    func.sum(SearchQualityDaily.eligible_searches).label("eligible"),
                    func.sum(SearchQualityDaily.empty_searches).label("empty"),
                    func.sum(SearchQualityDaily.unmeasurable_searches).label(
                        "unmeasurable",
                    ),
                )
                .where(SearchQualityDaily.day >= floor)
                .group_by(SearchQualityDaily.tool_name)
            )
            pair_stmt = (
                select(
                    SearchFollowupDaily.first_tool,
                    SearchFollowupDaily.second_tool,
                    func.sum(SearchFollowupDaily.followups).label("followups"),
                    func.sum(SearchFollowupDaily.disjoint_true).label("d_true"),
                    func.sum(SearchFollowupDaily.disjoint_false).label("d_false"),
                    func.sum(SearchFollowupDaily.disjoint_unknown).label("d_unknown"),
                )
                .where(SearchFollowupDaily.day >= floor)
                .group_by(
                    SearchFollowupDaily.first_tool, SearchFollowupDaily.second_tool,
                )
                .order_by(func.sum(SearchFollowupDaily.followups).desc())
            )
            if company_id:
                quality_stmt = quality_stmt.where(
                    SearchQualityDaily.company_id == company_id,
                )
                pair_stmt = pair_stmt.where(
                    SearchFollowupDaily.company_id == company_id,
                )

            quality = {
                row.tool_name: SearchQualityRow(
                    tool_name=row.tool_name,
                    eligible_searches=int(row.eligible or 0),
                    empty_searches=int(row.empty or 0),
                    unmeasurable_searches=int(row.unmeasurable or 0),
                    followed_up=0,
                )
                for row in (await session.execute(quality_stmt)).all()
            }
            pairs = [
                FollowupPairAggregate(
                    first_tool=row.first_tool,
                    second_tool=row.second_tool,
                    followups=int(row.followups or 0),
                    disjoint_true=int(row.d_true or 0),
                    disjoint_false=int(row.d_false or 0),
                    disjoint_unknown=int(row.d_unknown or 0),
                )
                for row in (await session.execute(pair_stmt)).all()
            ]

            # How much of what is being returned can no longer be repaired (AF-192).
            # A count over the ledger — at most `RECONCILE_HORIZON_DAYS` rows — not a
            # scan of raw, so a panel may ask for it on every load. It depends on
            # nothing the follow-up loop below computes, so it is asked ONCE, here,
            # inside the session that opened it.
            frozen_days = int(
                (
                    await session.execute(
                        select(func.count()).select_from(SearchQualityDay).where(
                            SearchQualityDay.frozen_reason.is_not(None),
                        ),
                    )
                ).scalar_one()
                or 0,
            )

        # `followed_up` is derived from the matrix rather than stored a second time, so
        # the per-tool number and the matrix can never disagree about the same window.
        for pair in pairs:
            row = quality.get(pair.first_tool)
            if row is not None:
                row.followed_up += pair.followups

        return quality, pairs, frozen_days
