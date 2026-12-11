"""A project's deletion or clear (ADR-180): the purge mark, archives, the sweep journals."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer

from state_service.models import (
    OrphanSweep,
    Project,
    ProjectArchive,
    VectorReconcile,
)
from state_service.project_purge_kinds import PURGE_CLEAR, PURGE_DELETE
from state_service.project_storage import ProjectStorage

#: Which of two vector reconcile passes is the later: its start, then its row (ADR-191).
_NEWEST_PASS_FIRST = (VectorReconcile.started_at.desc(), VectorReconcile.id.desc())


class ProjectPurgeStorage(ProjectStorage):
    """The purge mark, project archives and the sweep journals; reads the project through ``ProjectStorage``."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def set_project_purge(
        self, project_id: str, *, kind: str, requested_by: str,
    ) -> tuple[Project | None, str]:
        """Mark a project's deletion or clear as asked for; ``(project, refusal)``.

        One conditional UPDATE, so two people asking at once cannot both win. It
        lands when no purge is set, when the same kind is set (asking again
        re-arms a failed one: the error is cleared and the moment moves), or when
        the purge set has stopped on an error (a person may turn a failed clear
        into a delete). A different kind still RUNNING is refused, with the
        sentence in ``refusal`` and nothing written. ``(None, "")``: no project.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project)
                .where(Project.id == project_id)
                .where(or_(
                    Project.purge_kind.is_(None),
                    Project.purge_kind == kind,
                    Project.purge_error.is_not(None),
                ))
                .values(
                    purge_kind=kind,
                    purge_requested_at=datetime.now(UTC),
                    purge_requested_by=requested_by or None,
                    purge_error=None,
                ),
            )
            await session.commit()
            landed = bool(result.rowcount)  # type: ignore[attr-defined]
        project = await self.get_project(project_id)
        if project is None or landed:
            return project, ""
        running = "deleted" if project.purge_kind == PURGE_DELETE else "cleared"
        return project, (
            f"the project is being {running}; wait for that to finish, or for it to fail, "
            "before asking for something else"
        )

    async def set_project_purge_error(self, project_id: str, error: str) -> Project | None:
        """Record the step that ran out, on a project that has a purge set.

        ``None`` when there is no such project, or no purge to fail — a failure
        without a purge would show "deletion failed" for work nobody asked for.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project)
                .where(Project.id == project_id, Project.purge_kind.is_not(None))
                .values(purge_error=error),
            )
            await session.commit()
            if not result.rowcount:  # type: ignore[attr-defined]
                return None
        return await self.get_project(project_id)

    async def clear_project_purge(
        self, project_id: str, outcome: dict[str, Any],
    ) -> tuple[Project | None, bool]:
        """A clear finished: drop the marker and keep what it measured. ``(project, refused)``.

        One UPDATE for both, so no reader sees the clear gone without its outcome, or the
        outcome with the clear still running. ``finished_at`` is stamped here.

        Refused while a DELETE is set: its marker leaves with the row, and
        dropping it early would put a half-deleted project back in every listing.
        Idempotent on a project with no purge set — an activity retried after its
        write landed must not fail, and must not overwrite the outcome it already wrote.
        """
        recorded = {**outcome, "finished_at": datetime.now(UTC).isoformat()}
        async with self._session_factory() as session:
            await session.execute(
                update(Project)
                .where(Project.id == project_id, Project.purge_kind == PURGE_CLEAR)
                .values(
                    purge_kind=None, purge_requested_at=None,
                    purge_requested_by=None, purge_error=None,
                    last_clear=recorded,
                ),
            )
            await session.commit()
        project = await self.get_project(project_id)
        return project, bool(project is not None and project.purge_kind == PURGE_DELETE)

    async def save_project_archive(
        self,
        *,
        project_id: str,
        project_name: str,
        company_id: str | None,
        archived_by: str,
        reason: str,
        bundle: bytes,
        knowledge_entries: int,
        conventions: int,
    ) -> ProjectArchive:
        async with self._session_factory() as session:
            archive = ProjectArchive(
                id=str(uuid4()),
                project_id=project_id,
                project_name=project_name,
                company_id=company_id or None,
                archived_by=archived_by,
                reason=reason,
                bundle=bundle,
                bundle_bytes=len(bundle),
                knowledge_entries=knowledge_entries,
                conventions=conventions,
            )
            session.add(archive)
            await session.commit()
            await session.refresh(archive)
            return archive

    async def list_project_archives(self, company_id: str | None) -> list[ProjectArchive]:
        """Newest first, without the bundle bytes (``bundle`` is deferred).

        ``company_id`` None only through an explicit cross-tenant scope (ADR-065).
        """
        async with self._session_factory() as session:
            stmt = (
                select(ProjectArchive)
                .options(defer(ProjectArchive.bundle))
                .order_by(ProjectArchive.archived_at.desc())
            )
            if company_id is not None:
                stmt = stmt.where(ProjectArchive.company_id == company_id)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def get_project_archive(self, archive_id: str) -> ProjectArchive | None:
        async with self._session_factory() as session:
            result = await session.execute(
                select(ProjectArchive).where(ProjectArchive.id == archive_id),
            )
            return result.scalar_one_or_none()

    async def record_orphan_sweep(
        self,
        *,
        interval_seconds: int,
        failure: str,
        scopes_seen: int,
        live_projects: int,
        orphans: list[dict[str, Any]],
    ) -> None:
        """Replace the sweep's last look (one row, id 1)."""
        values = {
            "swept_at": datetime.now(UTC),
            "interval_seconds": interval_seconds,
            "failure": failure,
            "scopes_seen": scopes_seen,
            "live_projects": live_projects,
            "orphans": orphans,
        }
        async with self._session_factory() as session:
            await session.execute(
                pg_insert(OrphanSweep)
                .values(id=1, **values)
                .on_conflict_do_update(index_elements=[OrphanSweep.id], set_=values),
            )
            await session.commit()

    async def get_orphan_sweep(self) -> OrphanSweep | None:
        async with self._session_factory() as session:
            result = await session.execute(select(OrphanSweep).where(OrphanSweep.id == 1))
            return result.scalar_one_or_none()

    async def record_vector_reconcile(
        self,
        *,
        started_at: datetime,
        finished_at: datetime,
        interval_seconds: int,
        failure: str,
        removed: int,
        collections: list[dict[str, Any]],
    ) -> None:
        """Keep one pass, and drop every pass that is neither the latest nor the latest removal.

        One transaction: a reader never sees the new pass beside a removal row it replaced.
        """
        async with self._session_factory() as session:
            session.add(VectorReconcile(
                started_at=started_at, finished_at=finished_at, interval_seconds=interval_seconds,
                failure=failure, removed=removed, collections=collections,
            ))
            await session.flush()
            latest = select(VectorReconcile.id).order_by(*_NEWEST_PASS_FIRST).limit(1)
            last_removal = (
                select(VectorReconcile.id).where(VectorReconcile.removed > 0)
                .order_by(*_NEWEST_PASS_FIRST).limit(1)
            )
            await session.execute(delete(VectorReconcile).where(
                VectorReconcile.id.not_in(latest), VectorReconcile.id.not_in(last_removal),
            ))
            await session.commit()

    async def get_vector_reconcile(self) -> tuple[VectorReconcile | None, VectorReconcile | None]:
        """The latest pass and the latest that removed something; the same row when it is both."""
        async with self._session_factory() as session:
            latest = (await session.execute(
                select(VectorReconcile).order_by(*_NEWEST_PASS_FIRST).limit(1),
            )).scalar_one_or_none()
            last_removal = (await session.execute(
                select(VectorReconcile).where(VectorReconcile.removed > 0)
                .order_by(*_NEWEST_PASS_FIRST).limit(1),
            )).scalar_one_or_none()
            return latest, last_removal
