"""The ``audit_log`` rows (ADR-121: each names its project's company), and the audited delete other areas share."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    AuditLog,
)
from state_service.row_company import _companies_of_projects, _company_of_project

if TYPE_CHECKING:
    from sqlalchemy import Select


class AuditStorage:
    """The ``audit_log`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def record_audit_entries(
        self, entries: Sequence[dict[str, Any]],
    ) -> int:
        """Persist a batch of audit entries (ADR-023, P0.1).

        Each dict must contain ``entity_type``, ``entity_id``, ``action``
        and may contain ``actor_id``, ``project_id``, ``payload_before``,
        ``payload_after``, ``at``. Returns the number of rows written.

        Each row's company is its own project's company as of now, resolved here in one query
        for the whole batch; an entry without a resolvable project gets none (ADR-121). A
        caller-supplied ``company_id`` is a TypeError, not a quiet override.
        """
        if not entries:
            return 0
        async with self._session_factory() as session:
            companies = await _companies_of_projects(
                session, [e.get("project_id") for e in entries],
            )
            rows = [
                AuditLog(**e, company_id=companies.get(e.get("project_id") or ""))
                for e in entries
            ]
            session.add_all(rows)
            await session.commit()
            return len(rows)

    async def _delete_audited(
        self,
        *,
        stmt: Select[Any] | Callable[[AsyncSession], Awaitable[Any]],
        entity_type: str,
        entity_id: str,
        actor_id: str | None,
        project_id: str | None = None,
        redact: Callable[[Any], dict[str, object]],
    ) -> bool:
        """Delete the one row `stmt` selects or locks in this transaction, recording an audit row when it existed.

        Every credential and secret store shares this, rather than each delete growing
        its own copy, because the defect being fixed was an OMISSION: forge credentials
        vanished twice in two days (2026-08-22..23) and the database could not say when,
        by whom, or through which path, since that table was the only credential store
        writing no audit row. A per-method copy would have to be remembered five times,
        and the sixth table added next month would be forgotten the same way.

        `redact` is an ALLOWLIST, never a denylist: it names the fields worth keeping,
        so a column added later — plausibly another secret — is omitted by default
        rather than leaked by default. `tests/unit/test_state_service/
        test_audited_deletes_never_carry_a_secret.py` derives the forbidden set from
        the MODEL and fails if any encrypted column's value reaches a payload.

        `actor_id` is the caller's identity and is left None where the method does not
        receive one. It is NOT back-filled from the row's owner: a delete performed by
        an admin or a script would then be recorded as the owner's own action, and a
        confident wrong actor is worse for an investigation than an admitted blank.
        """
        async with self._session_factory() as session:
            row = await stmt(session) if callable(stmt) else (await session.execute(stmt)).scalar_one_or_none()
            if row is None:
                # A delete that removed nothing is not an event. Recording it would
                # bury the real ones under a stream of no-ops.
                return False
            before = redact(row)
            await session.delete(row)
            session.add(
                AuditLog(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    action="delete",
                    actor_id=actor_id,
                    project_id=project_id,
                    # A project's secret: the project's company. A user's own credential: none —
                    # it belongs to no tenant (ADR-121).
                    company_id=await _company_of_project(session, project_id),
                    payload_before=before,
                    payload_after=None,
                ),
            )
            # One commit: the row and the record of its removal land together or
            # neither does.
            await session.commit()
            return True

    async def list_audit_entries(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        project_id: str | None = None,
        limit: int = 100,
    ) -> Sequence[AuditLog]:
        """Fetch audit entries matching filters, newest first."""
        async with self._session_factory() as session:
            stmt = select(AuditLog).order_by(AuditLog.at.desc()).limit(limit)
            if entity_type:
                stmt = stmt.where(AuditLog.entity_type == entity_type)
            if entity_id:
                stmt = stmt.where(AuditLog.entity_id == entity_id)
            if project_id:
                stmt = stmt.where(AuditLog.project_id == project_id)
            result = await session.execute(stmt)
            return result.scalars().all()
