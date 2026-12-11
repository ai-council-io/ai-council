"""The knowledge-access rollup: the daily reconcile of raw delivery and render rows into
``knowledge_access_daily``.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from ai_council_shared.hook_events import HookEvent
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
from ai_council_telemetry.storage.models import (
    HOOK_DELIVERS_OR_RENDERS,
    TOOL_DELIVERS_KNOWLEDGE,
    ClientHookEvent,
    KnowledgeAccessDaily,
    KnowledgeAccessDay,
    McpToolCall,
)
from ai_council_telemetry.storage.rollup import (
    KNOWLEDGE_VERIFY_SLICE,
    MAX_DAYS_PER_PASS,
    RECONCILE_HORIZON_DAYS,
    RENDER_TIER_COLUMNS,
    DayFingerprint,
    LedgerDay,
    RenderReport,
    fold_day,
    horizon_floor,
    select_due_days,
    split_delivered,
    split_render,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _DeliveryRow:
    """One raw delivery row, in the shape ``fold_day`` reads."""

    id: int
    at: datetime
    delivered: list[str]
    company_id: str | None
    #: Who received it. The ONLY place session identity exists on this path — the
    #: aggregate is keyed by (company, fqn, day) — so `silent_client_hook_count` is
    #: computable here and nowhere downstream.
    session_id: str = ""


@dataclass(frozen=True)
class _RenderRow:
    """One raw render row, in the shape ``fold_day`` reads."""

    id: int
    at: datetime
    report: RenderReport
    company_id: str | None
    #: Who reported. A session that reported ANYTHING today counts as speaking, which
    #: is what keeps a delivery it did not account for in the residual rather than
    #: excusing it as silence.
    session_id: str = ""


class KnowledgeAccessRollupStorage(DayLedgerStorage):
    """The knowledge-access day reconcile, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def _raw_fingerprints(
        self, session: AsyncSession, floor: date,
    ) -> dict[date, DayFingerprint]:
        """What each day of raw delivery rows looks like right now.

        `(rows, sum of ids)` per source. The sum rather than the maximum because a
        maximum cannot see a LATE COMMIT of a lower id — the race the old settle
        window existed for — once a delete has kept the count still.
        """
        prints: dict[date, DayFingerprint] = {}

        tool_day = _utc_day(McpToolCall.started_at).label("day")
        for row in (
            await session.execute(
                select(
                    tool_day,
                    func.count().label("rows"),
                    func.coalesce(func.sum(McpToolCall.id), 0).label("id_sum"),
                )
                .where(McpToolCall.started_at >= floor, TOOL_DELIVERS_KNOWLEDGE)
                .group_by(tool_day),
            )
        ).all():
            prints[row.day] = DayFingerprint(
                tool_rows=int(row.rows), tool_id_sum=int(row.id_sum),
            )

        hook_day = _utc_day(ClientHookEvent.occurred_at).label("day")
        for row in (
            await session.execute(
                select(
                    hook_day,
                    func.count().label("rows"),
                    func.coalesce(func.sum(ClientHookEvent.id), 0).label("id_sum"),
                )
                .where(ClientHookEvent.occurred_at >= floor, HOOK_DELIVERS_OR_RENDERS)
                .group_by(hook_day),
            )
        ).all():
            current = prints.get(row.day, DayFingerprint())
            prints[row.day] = DayFingerprint(
                tool_rows=current.tool_rows,
                tool_id_sum=current.tool_id_sum,
                hook_rows=int(row.rows),
                hook_id_sum=int(row.id_sum),
            )

        return prints

    async def _reconcile_access_day(self, day: date) -> int:
        """Recompute one day's access rows from raw events; return rows written.

        Its own transaction, at REPEATABLE READ. Own transaction because a day is the
        unit of progress: one transaction spanning every due day would mean a first
        run that outlives its budget rolls back everything and repeats the same work
        on the next fire, forever. REPEATABLE READ because the fingerprint and the
        rows must come from ONE snapshot — under READ COMMITTED each statement takes a
        fresh one, and a row committing between the two reads could be recorded in the
        ledger as consumed without having been counted.
        """
        start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        end = start + timedelta(days=1)

        async with self._session_factory() as session, session.begin():
            await session.connection(
                execution_options={"isolation_level": "REPEATABLE READ"},
            )

            tool_rows = (
                await session.execute(
                    select(
                        McpToolCall.id,
                        McpToolCall.started_at,
                        McpToolCall.delivered_knowledge,
                        McpToolCall.company_id,
                    ).where(
                        McpToolCall.started_at >= start,
                        McpToolCall.started_at < end,
                        TOOL_DELIVERS_KNOWLEDGE,
                    ),
                )
            ).all()
            # ONE query for both kinds, split in Python. Two queries would be two
            # predicates over one table — the shape that let the fingerprint and the
            # recompute drift in AF-26 — and the day fingerprint counts these rows
            # TOGETHER, so a second query could return a set the fingerprint never saw.
            hook_rows = (
                await session.execute(
                    select(
                        ClientHookEvent.id,
                        ClientHookEvent.event_type,
                        ClientHookEvent.occurred_at,
                        ClientHookEvent.payload,
                        ClientHookEvent.company_id,
                        ClientHookEvent.session_id,
                    ).where(
                        ClientHookEvent.occurred_at >= start,
                        ClientHookEvent.occurred_at < end,
                        HOOK_DELIVERS_OR_RENDERS,
                    ),
                )
            ).all()
            rendered = [
                r for r in hook_rows
                if str(r.event_type) == HookEvent.KNOWLEDGE_RENDERED.value
            ]
            delivered = [
                r for r in hook_rows
                if str(r.event_type) == HookEvent.KNOWLEDGE_DELIVERED.value
            ]

            folded = fold_day(
                tool_events=[
                    _DeliveryRow(
                        id=r.id,
                        at=r.started_at,
                        delivered=list(r.delivered_knowledge or []),
                        company_id=r.company_id,
                    )
                    for r in tool_rows
                ],
                hook_events=[
                    _DeliveryRow(
                        id=r.id,
                        at=r.occurred_at,
                        delivered=split_delivered(r.payload),
                        company_id=r.company_id,
                        session_id=str(r.session_id or ""),
                    )
                    for r in delivered
                ],
                render_events=[
                    _RenderRow(
                        id=r.id,
                        at=r.occurred_at,
                        report=split_render(r.payload),
                        company_id=r.company_id,
                        session_id=str(r.session_id or ""),
                    )
                    for r in rendered
                ],
            )

            # Replace, never increment: that is what makes a re-run a no-op and what
            # removes the cursor arithmetic AF-16 broke. Carry-over rows are exempt by
            # an explicit predicate — they hold reads raw events can no longer account
            # for, so recomputing their day must not sweep them away.
            await session.execute(
                delete(KnowledgeAccessDaily).where(
                    KnowledgeAccessDaily.day == day,
                    KnowledgeAccessDaily.carryover.is_(False),
                ),
            )
            if folded:
                await session.execute(
                    insert(KnowledgeAccessDaily),
                    [
                        {
                            "day": day,
                            "company_id": row.company_id,
                            "fqn": row.fqn,
                            "tool_count": row.tool_count,
                            "hook_count": row.hook_count,
                            "last_at": row.last_at,
                            "carryover": False,
                            "silent_client_hook_count": row.silent_client_hook_count,
                            # Derived from the tier vocabulary rather than listed, so
                            # a tier added to `RENDER_TIERS` without a column fails at
                            # its gate instead of being folded and then dropped here.
                            **{
                                column: row.render.get(tier, 0)
                                for tier, column in RENDER_TIER_COLUMNS.items()
                            },
                        }
                        for row in folded
                    ],
                )

            # The ledger entry is written even when the day yielded no identifiers.
            # Without it a day whose delivering calls returned nothing would look
            # un-reconciled forever and be recomputed on every pass.
            fingerprint = DayFingerprint(
                tool_rows=len(tool_rows),
                tool_id_sum=sum(r.id for r in tool_rows),
                hook_rows=len(hook_rows),
                hook_id_sum=sum(r.id for r in hook_rows),
            )
            # `verified_at` moves on EVERY reconcile, whether the day was due or
            # merely audited: what it records is "these rows were recomputed from raw
            # at this moment", which is exactly as true either way. Setting it only on
            # the audit path would keep re-auditing the busiest days — the ones whose
            # fingerprints move constantly — and starve the quiet ones, which is the
            # opposite of the rotation's purpose.
            reconciled_at = datetime.now(UTC)
            await session.execute(
                pg_insert(KnowledgeAccessDay)
                .values(
                    day=day,
                    tool_rows=fingerprint.tool_rows,
                    tool_id_sum=fingerprint.tool_id_sum,
                    hook_rows=fingerprint.hook_rows,
                    hook_id_sum=fingerprint.hook_id_sum,
                    computed_at=reconciled_at,
                    verified_at=reconciled_at,
                )
                .on_conflict_do_update(
                    index_elements=[KnowledgeAccessDay.day],
                    set_={
                        "tool_rows": fingerprint.tool_rows,
                        "tool_id_sum": fingerprint.tool_id_sum,
                        "hook_rows": fingerprint.hook_rows,
                        "hook_id_sum": fingerprint.hook_id_sum,
                        "computed_at": reconciled_at,
                        "verified_at": reconciled_at,
                    },
                ),
            )

            return len(folded)

    @circuit_breaker("telemetry_db")
    @retry_with_backoff(max_attempts=3)
    async def rollup_knowledge_access(
        self,
        *,
        horizon_days: int = RECONCILE_HORIZON_DAYS,
        max_days: int = MAX_DAYS_PER_PASS,
        verify_slice: int = KNOWLEDGE_VERIFY_SLICE,
    ) -> dict[str, int]:
        """Reconcile the access aggregate with the raw events still present.

        Reconciliation, not accumulation: a day whose raw fingerprint has changed is
        recomputed from scratch and its rows replaced, so a re-run cannot double-count
        and a missed run loses nothing raw events still cover. There is no cursor to
        step over a row (AF-16) and no settle window to tune.

        A day that has vanished from raw entirely is left frozen — see
        :func:`select_due_days` for why that ambiguity is resolved in favour of
        keeping the number.
        """
        horizon_days = max(1, min(horizon_days, 3650))
        today = datetime.now(UTC).date()
        floor = horizon_floor(today, horizon_days)

        async with self._session_factory() as session:
            raw = await self._raw_fingerprints(
                session, datetime.combine(floor, datetime.min.time(), tzinfo=UTC),
            )
            ledger = {
                row.day: LedgerDay(
                    fingerprint=DayFingerprint(
                        tool_rows=row.tool_rows,
                        tool_id_sum=int(row.tool_id_sum),
                        hook_rows=row.hook_rows,
                        hook_id_sum=int(row.hook_id_sum),
                    ),
                    verified_at=row.verified_at,
                )
                for row in (
                    await session.execute(
                        select(
                            KnowledgeAccessDay.day,
                            KnowledgeAccessDay.tool_rows,
                            KnowledgeAccessDay.tool_id_sum,
                            KnowledgeAccessDay.hook_rows,
                            KnowledgeAccessDay.hook_id_sum,
                            KnowledgeAccessDay.verified_at,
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

        await self._stamp_frozen_days(KnowledgeAccessDay, plan)

        entries = 0
        for day in plan.all_days:
            entries += await self._reconcile_access_day(day)

        # Never silently: a bounded pass that says nothing reads as a total one.
        if plan.frozen_no_raw or plan.frozen_below_horizon or plan.deferred:
            logger.info(
                "knowledge_access rollup: %d day(s) frozen (raw events gone), "
                "%d beyond the %d-day horizon, %d deferred to the next pass",
                len(plan.frozen_no_raw), len(plan.frozen_below_horizon), horizon_days,
                plan.deferred,
            )

        return {
            "days_reconciled": len(plan.due),
            "days_verified": len(plan.verify),
            "days_frozen_no_raw": len(plan.frozen_no_raw),
            "days_below_horizon": len(plan.frozen_below_horizon),
            "events_read": sum(
                raw[day].tool_rows + raw[day].hook_rows for day in plan.all_days
            ),
            "entries_touched": entries,
        }
