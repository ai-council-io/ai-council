"""A project's ticket trackers: the person's tracker credential and the project's bindings to them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ai_council_shared.ticket_providers import id_space, tracker_project
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.audit_storage import AuditStorage
from state_service.models import (
    Project,
    ProjectTicketSource,
    TicketCredential,
)


class TicketBindingConflictError(Exception):
    """``add_project_ticket_source`` refused a binding the project cannot hold (ADR-173).

    Two refusals, one shape — the existing binding travels with the error so the refusal
    can name it:

    * ``duplicate`` — the project already reads this very tracker project. A second
      binding imports and distills every ticket twice, which on a large tracker
      (keycloak/keycloak: 20 544 issues, 2026-09-28) is days of agent time for nothing.
    * otherwise — the binding would bring a second ID SPACE into the project. Every
      reader finds a ticket by ``(project, external_id)`` (graph-service
      ``domain/tickets.py``), so two GitHub repositories (both with an issue #1), two
      Redmine servers, or a Redmine server and a GitHub repository would answer to one
      number with two tickets.
    """

    def __init__(self, existing: ProjectTicketSource, *, duplicate: bool) -> None:
        self.existing = existing
        self.duplicate = duplicate
        super().__init__(
            f"{existing.provider} binding {existing.id} "
            f"({existing.base_url} {existing.project_identifier}) "
            f"{'is the same tracker project' if duplicate else 'holds another id space'}",
        )


def _horizon_moves_earlier(current: datetime | None, new: datetime | None) -> bool:
    """Does moving an import horizon from ``current`` to ``new`` uncover unread history?

    ``None`` is the whole history, which nothing is earlier than.
    """
    if current is None:
        return False
    return new is None or new < current


class TicketSourceStorage(AuditStorage):
    """The ``ticket_credential`` and ``project_ticket_source`` rows; a credential delete is audited."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def get_ticket_credential(
        self,
        user_id: str,
        provider: str,
    ) -> TicketCredential | None:
        """Fetch the per-user ticket-system credential for user+provider.

        Returns ``None`` when the user has not registered their own credential for
        that tracker. Mirrors :meth:`get_docsource_credential`.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(TicketCredential).where(
                    TicketCredential.user_id == user_id,
                    TicketCredential.provider == provider,
                ),
            )
            return result.scalar_one_or_none()

    async def upsert_ticket_credential(
        self,
        *,
        user_id: str,
        provider: str,
        base_url: str,
        api_key_enc: bytes,
        account: str = "",
    ) -> TicketCredential:
        """Insert or update the per-user ticket-system credential row.

        ``INSERT ... ON CONFLICT DO UPDATE`` on ``(user_id, provider)`` —
        mirrors :meth:`upsert_docsource_credential`. Every saved value replaces the stored
        one, ``account`` included: a credential is the pair, and a Jira Cloud token kept
        beside the previous token's email would sign in as nobody.
        """
        from sqlalchemy.dialects.postgresql import insert

        saved = {"base_url": base_url, "api_key_enc": api_key_enc, "account": account}
        stmt = insert(TicketCredential).values(user_id=user_id, provider=provider, **saved)
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "provider"],
            set_={**{key: stmt.excluded[key] for key in saved}, "updated_at": func.now()},
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
            result = await session.execute(
                select(TicketCredential).where(
                    TicketCredential.user_id == user_id,
                    TicketCredential.provider == provider,
                ),
            )
            return result.scalar_one()

    async def delete_ticket_credential(
        self,
        user_id: str,
        provider: str,
    ) -> bool:
        """Delete the per-user credential row; returns True if one existed. Audited."""
        return await self._delete_audited(
            stmt=select(TicketCredential).where(
                TicketCredential.user_id == user_id,
                TicketCredential.provider == provider,
            ),
            entity_type="ticket_credential",
            entity_id=f"{user_id}:{provider}",
            actor_id=user_id,
            redact=lambda row: {
                "base_url": row.base_url,
                "has_api_key": bool(row.api_key_enc),
            },
        )

    async def add_project_ticket_source(
        self,
        *,
        project_id: str,
        provider: str,
        base_url: str,
        project_identifier: str,
        owner_id: str,
        import_since: datetime | None = None,
    ) -> ProjectTicketSource:
        """Insert a new tracker-project binding and return the persisted row.

        Refuses with :class:`TicketBindingConflictError` a binding the project cannot
        hold: a duplicate of one it has, or a second id space — a project reads its
        tickets from one Redmine server (any number of its projects) or one GitHub
        repository. The check reads the project's other bindings, so it and the insert
        run in ONE transaction under a lock on the project row — two concurrent binds of
        two repositories would otherwise both find the project empty and both succeed.

        What it cannot refuse: a Redmine project bound once by its key and once by its
        numeric id (see ``ai_council_shared.ticket_providers.tracker_project``).
        """
        wanted_space = id_space(provider, base_url, project_identifier)
        wanted_project = tracker_project(base_url, project_identifier)
        async with self._session_factory() as session:
            await session.execute(
                select(Project.id).where(Project.id == project_id).with_for_update(),
            )
            others = (
                await session.execute(
                    select(ProjectTicketSource)
                    .where(ProjectTicketSource.project_id == project_id)
                    .order_by(ProjectTicketSource.created_at),
                )
            ).scalars().all()
            for other in others:
                if id_space(other.provider, other.base_url, other.project_identifier) != wanted_space:
                    raise TicketBindingConflictError(other, duplicate=False)
                if tracker_project(other.base_url, other.project_identifier) == wanted_project:
                    raise TicketBindingConflictError(other, duplicate=True)
            row = ProjectTicketSource(
                project_id=project_id,
                provider=provider,
                base_url=base_url,
                project_identifier=project_identifier,
                owner_id=owner_id,
                import_since=import_since,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def list_project_ticket_sources(
        self, project_id: str,
    ) -> list[ProjectTicketSource]:
        """List every ticket-source binding for a project (enabled + disabled)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(ProjectTicketSource)
                .where(ProjectTicketSource.project_id == project_id)
                .order_by(ProjectTicketSource.created_at),
            )
            return list(result.scalars().all())

    async def delete_project_ticket_source(self, source_id: str) -> bool:
        """Delete one binding by id; returns True if a row existed."""
        async with self._session_factory() as session:
            result = await session.execute(
                delete(ProjectTicketSource).where(
                    ProjectTicketSource.id == source_id,
                ),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_ticket_source_enabled(
        self, source_id: str, enabled: bool,
    ) -> bool:
        """Toggle a binding's enabled flag; returns True if a row was updated."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(ProjectTicketSource)
                .where(ProjectTicketSource.id == source_id)
                .values(enabled=enabled),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_ticket_source_status_mapping(
        self, source_id: str, mapping: dict[str, str],
    ) -> bool:
        """Store what this binding's tracker statuses MEAN (ADR-112).

        The whole mapping is REPLACED, which is what the editor produces: a status the
        operator un-classified must go back to the tracker's own answer, and a merge
        would make un-classifying impossible. An empty dict is therefore a legitimate
        write, not a no-op.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(ProjectTicketSource)
                .where(ProjectTicketSource.id == source_id)
                .values(status_mapping=mapping),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_ticket_source_import_since(
        self, source_id: str, import_since: datetime | None,
    ) -> ProjectTicketSource | None:
        """Move a binding's import horizon (ADR-174); ``None`` when the binding is gone.

        ``import_since=None`` is the whole history. A horizon EARLIER than the binding's
        current one leaves a stretch of history nobody has read, so the cursor is cleared
        and the next sweep lists from the new horizon (tickets already imported come back
        unchanged and cost a listing, not a distillation). A LATER horizon moves only where
        future sweeps start: tickets already imported stay, because "import less from now
        on" does not ask to delete what a person already has.
        """
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(ProjectTicketSource)
                    .where(ProjectTicketSource.id == source_id)
                    .with_for_update(),
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            if _horizon_moves_earlier(row.import_since, import_since):
                row.sync_cursor = ""
            row.import_since = import_since
            await session.commit()
            await session.refresh(row)
            return row

    async def set_project_ticket_source_poll_status(
        self, source_id: str, status: str, error: str, reading_version: int | None = None,
    ) -> bool:
        """Record the outcome of a poll pass. Returns False (not NOT_FOUND) when
        the binding is gone — a sweep then moves on.

        ``reading_version`` is the reading the poll read the tracker with (ADR-173); ``None``
        — a poll that could not read — leaves the one the binding had."""
        values: dict[str, Any] = {
            "last_poll_status": status,
            "last_poll_error": error,
            "last_polled_at": func.now(),
        }
        if reading_version is not None:
            values["reading_version"] = reading_version
        async with self._session_factory() as session:
            result = await session.execute(
                update(ProjectTicketSource)
                .where(ProjectTicketSource.id == source_id)
                .values(**values),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def list_ticket_sources_for_poll(
        self, limit: int,
    ) -> list[ProjectTicketSource]:
        """Enumerate enabled bindings across all projects for the poll sweep."""
        async with self._session_factory() as session:
            stmt = (
                select(ProjectTicketSource)
                .where(ProjectTicketSource.enabled.is_(True))
                .order_by(ProjectTicketSource.created_at)
            )
            if limit > 0:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def update_ticket_source_cursor(
        self, source_id: str, cursor: str,
    ) -> bool:
        """Advance a binding's incremental ``sync_cursor`` watermark. Returns
        False (not NOT_FOUND) when the binding is gone — a sweep then moves on."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(ProjectTicketSource)
                .where(ProjectTicketSource.id == source_id)
                .values(sync_cursor=cursor),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]
