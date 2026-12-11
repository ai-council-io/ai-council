"""Keeping the ``telemetry`` database itself: monthly partitions ahead and archived behind, a user's
rows deleted on request (GDPR), and the health probe.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from sqlalchemy import (
    delete,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.storage.common import _TRANSIENT_DB_ERRORS, _rowcount
from ai_council_telemetry.storage.models import (
    AgentSession,
    ClientHookEvent,
    DataDeletionAudit,
    McpToolCall,
    SessionOutcome,
    TelemetryPartitionArchive,
)
from ai_council_telemetry.storage.rollup import (
    RECONCILE_HORIZON_DAYS,
)

logger = logging.getLogger(__name__)


#: The lower bound out of `FOR VALUES FROM ('2026-04-01 00:00:00+00') TO (...)`.
_PARTITION_FROM_RE = re.compile(r"FROM \('([^']+)'\)")


def _sqlstate_of(exc: SQLAlchemyError) -> str | None:
    """The five-character SQLSTATE behind a SQLAlchemy error, when there is one.

    The driver exception carries it as `sqlstate` (asyncpg) or `pgcode` (psycopg);
    a SQLAlchemy error raised without a driver behind it carries neither. The code is
    the part of a database failure worth putting in a log line an operator will act
    on — `42501` says "grant ownership", where the prose around it varies by driver
    and by locale.
    """
    orig = getattr(exc, "orig", None)
    for attr in ("sqlstate", "pgcode"):
        code = getattr(orig, attr, None)
        if isinstance(code, str) and code:
            return code
    return None


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    """Return ISO date strings ``[first_of_month, first_of_next_month)``."""
    start = f"{year:04d}-{month:02d}-01"
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    end = f"{next_year:04d}-{next_month:02d}-01"
    return start, end


def _offset_month(year: int, month: int, offset: int) -> tuple[int, int]:
    """Shift a 1-based (year, month) by ``offset`` months."""
    index = year * 12 + (month - 1) + offset
    return index // 12, index % 12 + 1


@dataclass(frozen=True)
class DeleteUserStats:
    """Result of a GDPR cascade delete for one user."""

    deleted_tool_calls: int
    deleted_sessions: int
    deleted_outcomes: int
    deleted_hook_events: int


class MaintenanceStorage:
    """Partitions, the GDPR delete and the health probe, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def ensure_monthly_partitions(self, *, months_ahead: int = 3) -> list[str]:
        """Idempotently create monthly partitions for the partitioned tables.

        ``mcp_tool_call`` (by ``started_at``) and ``client_hook_event`` (by
        ``occurred_at``) are RANGE-partitioned by month. The initial
        migration only provisions prev/current/next month and nothing else
        creates partitions over time. Once that window is exhausted, every
        partitioned write fails with ``CheckViolationError`` and telemetry
        ingestion silently stops — this happened in production: ingestion
        flatlined the day the last provisioned month ended.

        Called on service startup so each restart extends the window from
        the previous month through ``months_ahead`` months out. Idempotent
        via ``CREATE TABLE IF NOT EXISTS``. Returns the ensured partition
        names.

        Identifiers are derived from fixed parent names and computed
        integers (no user input), so the f-string DDL is injection-safe.
        """
        now = datetime.now(UTC)
        ensured: list[str] = []
        async with self._session_factory() as session:
            # What retention has already taken, so this does not put it back (AF-95).
            # The previous month is (re)created on EVERY startup, so without this a
            # dropped partition reappears empty at the next restart — and an empty
            # partition is indistinguishable from a live month with no traffic, which
            # is exactly why ADR-066 border 1 had to freeze every vanished day.
            archived = {
                (row.parent_table, row.partition_name)
                for row in (
                    await session.execute(
                        select(
                            TelemetryPartitionArchive.parent_table,
                            TelemetryPartitionArchive.partition_name,
                        ),
                    )
                ).all()
            }
            for parent in ("mcp_tool_call", "client_hook_event"):
                for offset in range(-1, months_ahead + 1):
                    year, month = _offset_month(now.year, now.month, offset)
                    start, end = _month_bounds(year, month)
                    partition = f"{parent}_y{year:04d}m{month:02d}"
                    if (parent, partition) in archived:
                        continue
                    await session.execute(
                        text(
                            f"CREATE TABLE IF NOT EXISTS {partition} "  # noqa: S608
                            f"PARTITION OF {parent} "
                            f"FOR VALUES FROM ('{start}') TO ('{end}')",
                        ),
                    )
                    ensured.append(partition)
            await session.commit()
        logger.info("Ensured %d telemetry monthly partitions", len(ensured))
        return ensured

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    async def archive_old_partitions(self, *, retention_months: int) -> dict[str, int]:
        """Drop raw partitions older than the window, and record that we did (AF-95).

        Nothing has ever removed a partition on this system, while every aggregate
        downstream reasons as though something did — the access aggregate exists
        *because* "the source is destroyed on a schedule". So this is not new policy;
        it is the policy the rest of the code was already written against.

        ## The journal is the point, not the DROP

        Dropping is one statement. What makes it usable is the row written in the same
        transaction: the partition CATALOGUE cannot say whether a missing month was
        removed by retention or erased by a GDPR cascade, because
        `ensure_monthly_partitions` recreates the previous month on every startup. The
        journal can, so a frozen day can finally say WHY it is frozen instead of the
        aggregate having to assume the worst for all of them.

        ## The window is bounded from below by the reconcile horizon

        The daily aggregates may recompute a day up to `RECONCILE_HORIZON_DAYS` back.
        A shorter retention window would take days they still had the right to
        recompute, silently converting "current" into "frozen". The floor is enforced
        here rather than trusted to configuration — a misconfigured window must not be
        able to destroy data the product still counts on.

        Row counts are taken BEFORE the drop, in the same transaction. Afterwards
        there is nothing left to count, and a retention pass that removed a million
        rows must not look like one that removed nothing.

        ## One transaction PER PARTITION, and the reason is not tidiness (AF-193)

        The atomic unit here is "a partition and the journal row that explains it",
        never "the whole pass". Found live: a partition created under a different
        owner answered `DROP` with `InsufficientPrivilegeError`, the pass-wide
        transaction rolled back, and every other due partition stayed. Ownership is
        not a transient condition, so that is not one late pass — it is retention
        stopped indefinitely by one table nobody can reach, on a system whose
        aggregates are written on the premise that raw data DOES disappear.

        A partition that cannot be archived is therefore skipped and COUNTED, never
        swallowed: `partitions_refused` travels back with the summary and each
        refusal is logged with its SQLSTATE. Skipping silently would be worse than
        failing whole, which is why the original all-or-nothing shape was the right
        first instinct — it just made the wrong item atomic.

        A refused partition gets no journal row. The journal means "retention
        removed this"; a row for a partition still on disk would make the catalogue
        lie in the one place built to keep it honest, and the next pass retries the
        partition for free once an operator fixes the ownership.

        One consequence worth stating: a refusal no longer reaches the
        `telemetry_db_write` circuit breaker, because it is no longer an exception
        leaving this method. That is the correct reading — "this role may not drop
        that table" says nothing about whether the database is healthy, and a
        permanently unreachable partition would otherwise trip the breaker for every
        other writer on the same name.
        """
        floor_months = -(-RECONCILE_HORIZON_DAYS // 30) + 1
        effective_months = max(retention_months, floor_months)
        if effective_months != retention_months:
            logger.warning(
                "telemetry retention of %d month(s) is shorter than the %d-day "
                "reconcile horizon; using %d month(s) instead — a shorter window "
                "would take days the aggregates may still recompute",
                retention_months, RECONCILE_HORIZON_DAYS, effective_months,
            )

        now = datetime.now(UTC)
        cutoff_year, cutoff_month = _offset_month(
            now.year, now.month, -effective_months,
        )
        cutoff = date(cutoff_year, cutoff_month, 1)

        due: list[tuple[str, str, date]] = []
        async with self._session_factory() as session:
            for parent in ("mcp_tool_call", "client_hook_event"):
                due.extend(
                    (parent, partition, month)
                    for partition, month in await self._partitions_of(session, parent)
                    if month < cutoff
                )

        archived = 0
        rows_dropped = 0
        refused = 0
        for parent, partition, month in due:
            try:
                # One transaction per partition: the drop and the row that explains
                # it stay atomic together, and a partition nobody can touch stops
                # itself rather than its neighbours (AF-193).
                async with self._session_factory() as session, session.begin():
                    count = int(
                        (
                            await session.execute(
                                text(f"SELECT COUNT(*) FROM {partition}"),  # noqa: S608
                            )
                        ).scalar_one()
                        or 0,
                    )
                    await session.execute(text(f"DROP TABLE IF EXISTS {partition}"))
                    await session.execute(
                        pg_insert(TelemetryPartitionArchive)
                        .values(
                            parent_table=parent,
                            partition_name=partition,
                            month=month,
                            archived_at=now,
                            rows_dropped=count,
                        )
                        .on_conflict_do_nothing(
                            constraint="uq_partition_archive_name",
                        ),
                    )
            except SQLAlchemyError as exc:
                # Named, not swallowed. The SQLSTATE is what tells an operator
                # whether to grant ownership (42501) or to look for a lock, and it
                # is the only part of the message that is stable enough to act on.
                refused += 1
                logger.warning(
                    "telemetry retention refused partition %s (%s, month %s): "
                    "%s %s — the pass continues with the rest",
                    partition, parent, month.isoformat(),
                    _sqlstate_of(exc) or type(exc).__name__,
                    getattr(getattr(exc, "orig", None), "message", "") or "",
                )
                continue
            archived += 1
            rows_dropped += count

        if archived or refused:
            logger.info(
                "telemetry retention: archived %d partition(s), %d row(s), "
                "refused %d, keeping %d month(s)",
                archived, rows_dropped, refused, effective_months,
            )
        return {
            "partitions_archived": archived,
            "rows_dropped": rows_dropped,
            "partitions_refused": refused,
            "retention_months": effective_months,
        }

    @staticmethod
    async def _partitions_of(
        session: AsyncSession, parent: str,
    ) -> list[tuple[str, date]]:
        """Existing partitions of ``parent`` and the month each one covers.

        Read from `pg_inherits`, not from the naming convention: the name is how this
        service happens to create them, and a partition attached by hand or by an
        older migration is still a partition. The lower bound comes out of the
        partition's own expression, so the answer is what PostgreSQL believes rather
        than what a parser guessed.
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT c.relname AS name,
                           pg_get_expr(c.relpartbound, c.oid) AS bound
                    FROM pg_inherits i
                    JOIN pg_class c ON c.oid = i.inhrelid
                    JOIN pg_class p ON p.oid = i.inhparent
                    WHERE p.relname = :parent
                    """,
                ),
                {"parent": parent},
            )
        ).all()

        found: list[tuple[str, date]] = []
        for row in rows:
            match = _PARTITION_FROM_RE.search(row.bound or "")
            if match is None:
                # A DEFAULT partition, or a bound this reader does not understand.
                # Skipped rather than guessed at: dropping the wrong partition is not
                # a mistake that can be undone.
                logger.warning(
                    "partition %s has an unreadable bound %r; retention skips it",
                    row.name, row.bound,
                )
                continue
            found.append((row.name, date.fromisoformat(match.group(1)[:10])))
        return found

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    async def delete_user_telemetry(
        self,
        *,
        user_id: str,
        requested_by_user_id: str,
    ) -> DeleteUserStats:
        """Cascade-delete all telemetry rows for a user in one transaction.

        Also collects all ``session_id`` values owned by the user so the
        cascade reaches ``mcp_tool_call`` and ``client_hook_event`` rows
        keyed on session_id (those tables have no ``user_id`` FK path
        via agent_session). Finally, writes an audit entry of type
        ``user_data_deleted`` into ``client_hook_event`` for the operator.
        """
        async with self._session_factory() as session:
            # 1. Find all session_ids owned by the user in agent_session.
            sessions_result = await session.execute(
                select(AgentSession.session_id).where(
                    AgentSession.user_id == user_id,
                ),
            )
            user_session_ids: list[str] = list(sessions_result.scalars().all())

            # 2. Delete mcp_tool_call rows — both by user_id and by
            #    session_id (sessions may be missing user_id in raw rows).
            mcp_deleted = 0
            if user_session_ids:
                mcp_deleted += _rowcount(
                    await session.execute(
                        delete(McpToolCall).where(
                            McpToolCall.session_id.in_(user_session_ids),
                        ),
                    ),
                )
            mcp_deleted += _rowcount(
                await session.execute(
                    delete(McpToolCall).where(McpToolCall.user_id == user_id),
                ),
            )

            # 3. Delete client_hook_event rows.
            hook_deleted = 0
            if user_session_ids:
                hook_deleted += _rowcount(
                    await session.execute(
                        delete(ClientHookEvent).where(
                            ClientHookEvent.session_id.in_(user_session_ids),
                        ),
                    ),
                )
            hook_deleted += _rowcount(
                await session.execute(
                    delete(ClientHookEvent).where(
                        ClientHookEvent.user_id == user_id,
                    ),
                ),
            )

            # 4. Delete outcomes (via FK cascade from agent_session), but
            #    count them explicitly first.
            outcome_result = await session.execute(
                select(func.count()).select_from(SessionOutcome).where(
                    SessionOutcome.session_id.in_(user_session_ids),
                ),
            )
            outcomes_deleted = int(outcome_result.scalar_one() or 0)

            # 5. Delete agent_session — FK cascade drops session_outcome.
            sessions_deleted = 0
            if user_session_ids:
                sessions_deleted = _rowcount(
                    await session.execute(
                        delete(AgentSession).where(
                            AgentSession.user_id == user_id,
                        ),
                    ),
                )

            # 6. Audit record — same transaction, its own table (AF-114).
            #
            # Not a `client_hook_event` any more. That row lived under
            # `session_id = "gdpr-delete-<uuid>"`, a session nobody ran, and carried
            # the deleted user's UUID in a text key minted by the cascade that was
            # purging that UUID. It also sat in the month-partitioned table retention
            # will drop, which is the one thing a legal record of an erasure may not
            # do.
            session.add(
                DataDeletionAudit(
                    deleted_at=datetime.now(UTC),
                    target_user_id=user_id,
                    requested_by_user_id=requested_by_user_id or None,
                    deleted_tool_calls=mcp_deleted,
                    deleted_sessions=sessions_deleted,
                    deleted_outcomes=outcomes_deleted,
                    deleted_hook_events=hook_deleted,
                ),
            )

            await session.commit()

        return DeleteUserStats(
            deleted_tool_calls=mcp_deleted,
            deleted_sessions=sessions_deleted,
            deleted_outcomes=outcomes_deleted,
            deleted_hook_events=hook_deleted,
        )

    async def ping(self) -> bool:
        """Lightweight readiness probe — executes ``SELECT 1``."""
        try:
            async with self._session_factory() as session:
                await session.execute(text("SELECT 1"))
            return True
        except SQLAlchemyError:
            return False
