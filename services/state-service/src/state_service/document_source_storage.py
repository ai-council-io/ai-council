"""A project's document sources: the person's credential, the bindings, the files read, the ingest runs."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.audit_storage import AuditStorage
from state_service.models import (
    DocSourceCredential,
    DocumentIngestRun,
    DocumentSourceFile,
    Project,
    ProjectDocumentSource,
    User,
)
from state_service.stored_text import _fit_to_column


class DocumentSourceStorage(AuditStorage):
    """The document-source rows: credential, binding, file, ingest run; a credential delete is audited."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def get_docsource_credential(
        self,
        user_id: str,
        provider: str,
    ) -> DocSourceCredential | None:
        """Fetch the per-user Google OAuth-app credential for user+provider.

        Returns ``None`` when the user has not registered their own Google
        application. Mirrors :meth:`get_forge_credential`.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(DocSourceCredential).where(
                    DocSourceCredential.user_id == user_id,
                    DocSourceCredential.provider == provider,
                ),
            )
            return result.scalar_one_or_none()

    async def upsert_docsource_credential(
        self,
        *,
        user_id: str,
        provider: str,
        client_id: str,
        client_secret_enc: bytes,
    ) -> DocSourceCredential:
        """Insert or update the per-user Google OAuth-app credential row.

        ``INSERT ... ON CONFLICT DO UPDATE`` on ``(user_id, provider)`` —
        mirrors :meth:`upsert_forge_credential`.
        """
        from sqlalchemy.dialects.postgresql import insert

        stmt = insert(DocSourceCredential).values(
            user_id=user_id,
            provider=provider,
            client_id=client_id,
            client_secret_enc=client_secret_enc,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "provider"],
            set_={
                "client_id": stmt.excluded.client_id,
                "client_secret_enc": stmt.excluded.client_secret_enc,
                "updated_at": func.now(),
            },
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
            result = await session.execute(
                select(DocSourceCredential).where(
                    DocSourceCredential.user_id == user_id,
                    DocSourceCredential.provider == provider,
                ),
            )
            return result.scalar_one()

    async def delete_docsource_credential(
        self,
        user_id: str,
        provider: str,
    ) -> bool:
        """Delete the per-user credential row; returns True if one existed. Audited."""
        return await self._delete_audited(
            stmt=select(DocSourceCredential).where(
                DocSourceCredential.user_id == user_id,
                DocSourceCredential.provider == provider,
            ),
            entity_type="docsource_credential",
            entity_id=f"{user_id}:{provider}",
            actor_id=user_id,
            redact=lambda row: {
                "client_id": row.client_id,
                "has_secret": bool(row.client_secret_enc),
            },
        )

    async def add_project_document_source(
        self,
        *,
        project_id: str,
        provider: str,
        folder_id: str,
        folder_name: str,
        owner_id: str,
    ) -> ProjectDocumentSource:
        """Insert a new folder binding and return the persisted row."""
        row = ProjectDocumentSource(
            project_id=project_id,
            provider=provider,
            folder_id=folder_id,
            folder_name=folder_name,
            owner_id=owner_id,
        )
        async with self._session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def list_project_document_sources(
        self, project_id: str,
    ) -> list[ProjectDocumentSource]:
        """List every folder binding for a project (enabled and disabled)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(ProjectDocumentSource)
                .where(ProjectDocumentSource.project_id == project_id)
                .order_by(ProjectDocumentSource.created_at),
            )
            return list(result.scalars().all())

    async def delete_project_document_source(self, source_id: str) -> bool:
        """Delete one binding by id; returns True if a row existed."""
        async with self._session_factory() as session:
            result = await session.execute(
                delete(ProjectDocumentSource).where(
                    ProjectDocumentSource.id == source_id,
                ),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_document_source_enabled(
        self, source_id: str, enabled: bool,
    ) -> bool:
        """Toggle a binding's enabled flag; returns True if a row was updated."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(ProjectDocumentSource)
                .where(ProjectDocumentSource.id == source_id)
                .values(enabled=enabled),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_document_source_poll_status(
        self, source_id: str, status: str, error: str,
    ) -> bool:
        """Record the outcome of a poll pass. Returns False (not NOT_FOUND) when
        the binding is gone — a sweep then moves on."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(ProjectDocumentSource)
                .where(ProjectDocumentSource.id == source_id)
                .values(
                    last_poll_status=status,
                    last_poll_error=error,
                    last_polled_at=func.now(),
                ),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def list_document_sources_for_poll(
        self, limit: int,
    ) -> list[tuple[ProjectDocumentSource, str, str]]:
        """Enumerate enabled bindings across all projects for the poll sweep.

        Returns ``(binding, project_company_id, owner_role)`` triples: the
        background ingest acts AS the binding owner (whose Google Drive it is),
        so it mints a Council token from the owner's platform role + the project's
        company. Outer-joined so a company-less (legacy) project or a
        deactivated owner still yields the binding — the sweep decides what to do
        (a missing owner is skipped upstream). ``company_id`` defaults to "" and
        ``role`` to "user" when the joined row is absent.
        """
        async with self._session_factory() as session:
            stmt = (
                select(ProjectDocumentSource, Project.company_id, User.role)
                .outerjoin(Project, ProjectDocumentSource.project_id == Project.id)
                .outerjoin(User, ProjectDocumentSource.owner_id == User.id)
                .where(ProjectDocumentSource.enabled.is_(True))
                .order_by(ProjectDocumentSource.created_at)
            )
            if limit > 0:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return [
                (binding, company_id or "", role or "user")
                for binding, company_id, role in result.all()
            ]

    async def list_document_source_files(
        self, source_id: str,
    ) -> list[DocumentSourceFile]:
        """Every known file (watermark row) for a binding."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(DocumentSourceFile).where(
                    DocumentSourceFile.source_id == source_id,
                ),
            )
            return list(result.scalars().all())

    async def upsert_document_source_file(
        self,
        *,
        source_id: str,
        file_id: str,
        fingerprint: str,
        mime_type: str,
        name: str,
        modified_time: datetime | None,
        ingest_status: str,
        ingest_error: str,
        last_ingested_at: datetime | None,
    ) -> DocumentSourceFile:
        """Insert or update one file's watermark row on ``(source_id, file_id)``."""
        from sqlalchemy.dialects.postgresql import insert

        values = {
            "source_id": source_id,
            "file_id": file_id,
            "fingerprint": fingerprint,
            "mime_type": mime_type,
            "name": name,
            "modified_time": modified_time,
            "ingest_status": ingest_status,
            "ingest_error": ingest_error,
            "last_ingested_at": last_ingested_at,
        }
        stmt = insert(DocumentSourceFile).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["source_id", "file_id"],
            set_={k: stmt.excluded[k] for k in values if k not in ("source_id", "file_id")},
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
            result = await session.execute(
                select(DocumentSourceFile).where(
                    DocumentSourceFile.source_id == source_id,
                    DocumentSourceFile.file_id == file_id,
                ),
            )
            return result.scalar_one()

    async def mark_document_source_files_stale(
        self, source_id: str, file_ids: list[str],
    ) -> int:
        """Mark the given files ``stale`` (source doc deleted/unshared).

        Returns the number of rows updated.
        """
        if not file_ids:
            return 0
        async with self._session_factory() as session:
            result = await session.execute(
                update(DocumentSourceFile)
                .where(
                    DocumentSourceFile.source_id == source_id,
                    DocumentSourceFile.file_id.in_(file_ids),
                )
                .values(ingest_status="stale"),
            )
            await session.commit()
            return int(result.rowcount)  # type: ignore[attr-defined]

    async def record_document_ingest_run(
        self,
        *,
        source_id: str,
        file_id: str,
        file_name: str,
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
    ) -> DocumentIngestRun:
        """Append one ingest-journal row and return it."""
        row = DocumentIngestRun(
            source_id=source_id,
            file_id=file_id,
            file_name=_fit_to_column(DocumentIngestRun, "file_name", file_name),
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

    async def list_document_ingest_runs(
        self, source_id: str, limit: int, offset: int,
    ) -> list[DocumentIngestRun]:
        """Ingest journal for a binding, newest first."""
        async with self._session_factory() as session:
            stmt = (
                select(DocumentIngestRun)
                .where(DocumentIngestRun.source_id == source_id)
                .order_by(DocumentIngestRun.started_at.desc())
                .offset(offset)
            )
            if limit > 0:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())
