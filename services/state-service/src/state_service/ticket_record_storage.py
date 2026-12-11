"""The tickets read from a tracker: their records, the ingest-run journal, the distillation queue."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    ProjectTicketSource,
    TicketIngestRun,
    TicketRecord,
)
from state_service.stored_text import _fit_to_column


@dataclass(frozen=True)
class TicketRecordCounts:
    """How far one binding has got, counted from its ``ticket_record`` rows."""

    total: int = 0
    distilled: int = 0
    pending: int = 0
    #: Records an older reading of the tracker wrote than the one the binding was last polled
    #: with, stale ones aside (ADR-173). ``None`` while no poll has named its reading.
    to_reread: int | None = None


class TicketRecordStorage:
    """The ``ticket_record`` and ``ticket_ingest_run`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def list_ticket_records(
        self,
        source_id: str,
        *,
        external_ids: Sequence[str] = (),
        distill_status: str = "",
        distilled_since: datetime | None = None,
        limit: int = 0,
        read_before_version: int = 0,
    ) -> list[TicketRecord]:
        """The ticket records of one binding — by default all of them, else a SLICE.

        Every filter narrows, and a sweep asks for the slice it works on (ADR-174): the
        ids of one listing page, the oldest pending, the recently distilled, what an older
        reading of the tracker wrote (``read_before_version``, ADR-173 — stale records
        aside: their ticket is gone, there is nothing to read again). The whole
        binding is 20 544 rows for keycloak/keycloak (2026-09-28), so a caller reading it
        every fifteen minutes does work proportional to the tracker's whole history.

        ``external_ids`` empty means NO filter, not "none of them" — the wire cannot tell
        the two apart, so a caller with an empty page must not call at all.

        Ordered oldest ``updated_on`` first (a row that never had one first of all), then
        by ``external_id``, so a bounded slice is the part that has waited longest.
        """
        stmt = select(TicketRecord).where(TicketRecord.source_id == source_id)
        if external_ids:
            stmt = stmt.where(TicketRecord.external_id.in_(list(external_ids)))
        if distill_status:
            stmt = stmt.where(TicketRecord.distill_status == distill_status)
        if distilled_since is not None:
            stmt = stmt.where(TicketRecord.last_distilled_at >= distilled_since)
        if read_before_version > 0:
            stmt = stmt.where(
                TicketRecord.reading_version < read_before_version,
                TicketRecord.distill_status != "stale",
            )
        stmt = stmt.order_by(
            TicketRecord.updated_on.asc().nulls_first(), TicketRecord.external_id,
        )
        if limit > 0:
            stmt = stmt.limit(limit)
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def list_shared_distill_notes(self, source_id: str) -> list[TicketRecord]:
        """Distilled records of one binding whose note another distilled record also holds.

        AF-147: two records naming one ``knowledge_fqn`` mean one distillation overwrote
        another's note. Asked of the store with a ``GROUP BY`` rather than by reading
        every record of the binding into the sweep. Ordered by note, then ticket.
        """
        shared = (
            select(TicketRecord.knowledge_fqn)
            .where(
                TicketRecord.source_id == source_id,
                TicketRecord.distill_status == "distilled",
                TicketRecord.knowledge_fqn != "",
            )
            .group_by(TicketRecord.knowledge_fqn)
            .having(func.count() > 1)
        )
        async with self._session_factory() as session:
            result = await session.execute(
                select(TicketRecord)
                .where(
                    TicketRecord.source_id == source_id,
                    TicketRecord.distill_status == "distilled",
                    TicketRecord.knowledge_fqn.in_(shared),
                )
                .order_by(TicketRecord.knowledge_fqn, TicketRecord.external_id),
            )
            return list(result.scalars().all())

    async def count_ticket_records(
        self, source_ids: Sequence[str],
    ) -> dict[str, TicketRecordCounts]:
        """Per binding: every record, the distilled, the pending, those an older reading
        wrote — one grouped query from the bindings outward.

        A binding with no records is counted with zeros: it was counted, and it holds
        nothing yet. ``to_reread`` stays ``None`` for a binding no poll has named its reading
        for — until then it cannot be counted, and a zero would say "nothing waits".
        """
        if not source_ids:
            return {}
        record = TicketRecord.external_id
        async with self._session_factory() as session:
            result = await session.execute(
                select(
                    ProjectTicketSource.id,
                    ProjectTicketSource.reading_version,
                    func.count(record),
                    func.count(record).filter(TicketRecord.distill_status == "distilled"),
                    func.count(record).filter(TicketRecord.distill_status == "pending"),
                    func.count(record).filter(
                        TicketRecord.reading_version < ProjectTicketSource.reading_version,
                        TicketRecord.distill_status != "stale",
                    ),
                )
                .select_from(ProjectTicketSource)
                .outerjoin(TicketRecord, TicketRecord.source_id == ProjectTicketSource.id)
                .where(ProjectTicketSource.id.in_(list(source_ids)))
                .group_by(ProjectTicketSource.id, ProjectTicketSource.reading_version),
            )
            counted = {
                source_id: TicketRecordCounts(
                    total=int(total), distilled=int(distilled), pending=int(pending),
                    to_reread=None if reading is None else int(to_reread),
                )
                for source_id, reading, total, distilled, pending, to_reread in result.all()
            }
        return {source_id: counted.get(source_id, TicketRecordCounts()) for source_id in source_ids}

    async def upsert_ticket_record(
        self,
        *,
        source_id: str,
        external_id: str,
        fingerprint: str,
        subject: str,
        updated_on: datetime | None,
        distill_status: str,
        distill_error: str,
        knowledge_fqn: str,
        graph_fqn: str,
        last_distilled_at: datetime | None,
        reading_version: int = 0,
    ) -> TicketRecord:
        """Insert or update one ticket's watermark on ``(source_id, external_id)`` — the
        whole row, the reading that wrote it included (ADR-173)."""
        from sqlalchemy.dialects.postgresql import insert

        values = {
            "source_id": source_id,
            "external_id": external_id,
            "fingerprint": fingerprint,
            "subject": subject,
            "updated_on": updated_on,
            "distill_status": distill_status,
            "distill_error": distill_error,
            "knowledge_fqn": knowledge_fqn,
            "graph_fqn": graph_fqn,
            "last_distilled_at": last_distilled_at,
            "reading_version": reading_version,
        }
        stmt = insert(TicketRecord).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["source_id", "external_id"],
            set_={
                k: stmt.excluded[k]
                for k in values
                if k not in ("source_id", "external_id")
            },
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
            result = await session.execute(
                select(TicketRecord).where(
                    TicketRecord.source_id == source_id,
                    TicketRecord.external_id == external_id,
                ),
            )
            return result.scalar_one()

    async def mark_ticket_records_stale(
        self, source_id: str, external_ids: list[str],
    ) -> int:
        """Mark the given tickets ``stale`` (ticket deleted/unshared).

        Returns the number of rows updated.
        """
        if not external_ids:
            return 0
        async with self._session_factory() as session:
            result = await session.execute(
                update(TicketRecord)
                .where(
                    TicketRecord.source_id == source_id,
                    TicketRecord.external_id.in_(external_ids),
                )
                .values(distill_status="stale"),
            )
            await session.commit()
            return int(result.rowcount)  # type: ignore[attr-defined]

    async def record_ticket_ingest_run(
        self,
        *,
        source_id: str,
        external_id: str,
        ticket_subject: str,
        status: str,
        entries_written: int,
        error: str,
        # ``None`` means the run was not measured — never coerce to False, which would
        # claim a correction was considered and not needed.
        corrected: bool | None,
        attempts: int | None,
        # Tools the agent reached for and did not get. Empty is the ordinary case; a
        # name says an unattended job wanted a capability its allowlist does not grant.
        refused_tools: list[str],
        finished_at: datetime | None,
    ) -> TicketIngestRun:
        """Append one distill-journal row and return it."""
        row = TicketIngestRun(
            source_id=source_id,
            external_id=external_id,
            ticket_subject=_fit_to_column(TicketIngestRun, "ticket_subject", ticket_subject),
            status=status,
            entries_written=entries_written,
            error=error,
            corrected=corrected,
            attempts=attempts,
            refused_tools=list(refused_tools),
            finished_at=finished_at,
        )
        async with self._session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def list_ticket_ingest_runs(
        self, source_id: str, limit: int, offset: int,
    ) -> list[TicketIngestRun]:
        """Distill journal for a binding, newest first."""
        async with self._session_factory() as session:
            stmt = (
                select(TicketIngestRun)
                .where(TicketIngestRun.source_id == source_id)
                .order_by(TicketIngestRun.started_at.desc())
                .offset(offset)
            )
            if limit > 0:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def ticket_distill_queue(self, project_id: str, since: datetime) -> tuple[int, int]:
        """One project's ticket distillation: how many wait, and how many were handed to the
        agent since ``since`` (KC-2.18).

        Waiting counts the pending records of the project's ENABLED bindings — a disabled binding
        is not swept, so its pending records wait for nobody. Handed counts every journalled
        attempt, distilled or failed: a failed attempt spent the agent's time as surely as a
        distilled one, and counting only successes would let a ticket that keeps failing spend
        without limit. A "skipped" row handed nothing and is not counted.
        """
        enabled_sources = select(ProjectTicketSource.id).where(
            ProjectTicketSource.project_id == project_id, ProjectTicketSource.enabled.is_(True),
        )
        project_sources = select(ProjectTicketSource.id).where(
            ProjectTicketSource.project_id == project_id,
        )
        pending = select(func.count()).select_from(TicketRecord).where(
            TicketRecord.source_id.in_(enabled_sources), TicketRecord.distill_status == "pending",
        )
        handed = select(func.count()).select_from(TicketIngestRun).where(
            TicketIngestRun.source_id.in_(project_sources),
            TicketIngestRun.started_at >= since,
            TicketIngestRun.status.in_(("distilled", "failed")),
        )
        async with self._session_factory() as session:
            waiting = int((await session.execute(pending)).scalar_one())
            spent = int((await session.execute(handed)).scalar_one())
        return waiting, spent
