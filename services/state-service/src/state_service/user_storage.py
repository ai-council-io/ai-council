"""The ``users`` rows: create, read, list, update, and the company backfill of rows written before ADR-041."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.canonical_ids import _canonical_uuid
from state_service.models import (
    User,
)

logger = logging.getLogger(__name__)


class UserStorage:
    """The ``users`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    # The ROOT tables of migration 028: rows that define a tenant boundary themselves rather than
    # inheriting one from an owner. Frozen to 028's scope on purpose — the pass exists to move
    # single-tenant data from before that migration under the default company, and a table added
    # later has no such data. Child tables (a row owned by a project or a VM) must never appear
    # here: ``tests/unit/test_state_service/test_every_child_row_names_its_company.py`` derives
    # them from the models and fails if one does. Fixed identifiers (not user input), so the
    # f-string below is injection-safe.
    _LEGACY_TENANT_ROOTS: tuple[str, ...] = (
        "projects",
        "user_oauth_token",
        "forge_installation",
        "developer_vm",
    )

    async def backfill_company_id(self, company_id: str) -> int:
        """Give legacy ROOT rows that still have no company the default one (idempotent).

        What this does NOT do: touch a row that belongs to a project or a VM. It used to — all
        eleven tenant tables — and because no writer of those rows named a company, every start
        filed each new child row under the default company, whichever company its project was
        in (ADR-121; 607 audit rows and 962 analysis jobs on the local stand, 2026-09-21). A
        child row now takes its owner's company when it is written, and one whose owner cannot
        be resolved stays without a company: unknown is not the default.

        It still does what ADR-041 phase 1.4 needed it for: single-tenant data from before migration
        028 becomes visible under the default company. Returns the number of rows updated
        (0 once every legacy root row is stamped).
        """
        total = 0
        async with self._session_factory() as session:
            for table in self._LEGACY_TENANT_ROOTS:
                result = await session.execute(
                    text(
                        f"UPDATE {table} SET company_id = :cid "  # noqa: S608 — fixed identifiers
                        "WHERE company_id IS NULL",
                    ),
                    {"cid": company_id},
                )
                # UPDATE returns a CursorResult; pyright narrows to base Result
                # (see other rowcount usages in this file for the same ignore).
                total += result.rowcount or 0  # type: ignore[attr-defined]
            await session.commit()
        if total:
            logger.info("Backfilled company_id on %d rows -> %s", total, company_id)
        return total

    async def get_user_by_email(self, email: str) -> User | None:
        """Fetch a user by email address."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(User).where(User.email == email)
            )
            return result.scalar_one_or_none()

    async def create_user(
        self,
        email: str,
        name: str,
        password_hash: str,
        role: str = "user",
    ) -> User:
        """Create a new user with a pre-hashed password."""
        async with self._session_factory() as session:
            user = User(
                email=email, name=name, password_hash=password_hash, role=role,
            )
            session.add(user)
            await session.commit()
            await session.refresh(user)
            logger.info("User created: id=%s, email=%s, role=%s", user.id, user.email, user.role)
            return user

    async def has_any_users(self) -> bool:
        """Check if at least one user exists."""
        async with self._session_factory() as session:
            result = await session.execute(select(User.id).limit(1))
            return result.first() is not None

    async def count_users(self) -> int:
        """Return the total number of users."""
        async with self._session_factory() as session:
            result = await session.execute(select(func.count()).select_from(User))
            return int(result.scalar_one())

    async def get_user(self, user_id: str) -> User | None:
        """Fetch a user by ID."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(User).where(User.id == user_id)
            )
            return result.scalar_one_or_none()

    async def batch_get_users(self, user_ids: Sequence[str]) -> Sequence[User]:
        """Fetch multiple users by ID in a single round-trip.

        Missing IDs are silently dropped — the caller reconciles input vs
        output. An id that is not a UUID names no user and is dropped the
        same way, before the query: Postgres would refuse it as a ``uuid``
        parameter and fail the whole batch. Empty input short-circuits
        without hitting the DB.
        """
        ids: list[str] = []
        for raw in user_ids:
            try:
                ids.append(_canonical_uuid(raw))
            except ValueError:
                continue
        if not ids:
            return []
        async with self._session_factory() as session:
            result = await session.execute(
                select(User).where(User.id.in_(ids)),
            )
            return list(result.scalars().all())

    async def list_users(
        self, offset: int = 0, limit: int = 50,
    ) -> tuple[Sequence[User], int]:
        """List users with pagination. Returns (users, total_count)."""
        async with self._session_factory() as session:
            total_result = await session.execute(
                select(func.count()).select_from(User)
            )
            total = total_result.scalar_one()

            stmt = (
                select(User)
                .order_by(User.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
            result = await session.execute(stmt)
            return result.scalars().all(), total

    async def update_user(self, user_id: str, **kwargs: object) -> User | None:
        """Update user fields (name, role, is_active)."""
        if not kwargs:
            return await self.get_user(user_id)
        async with self._session_factory() as session:
            await session.execute(
                update(User).where(User.id == user_id).values(**kwargs)
            )
            await session.commit()
            result = await session.execute(
                select(User).where(User.id == user_id)
            )
            return result.scalar_one_or_none()

    async def update_last_login(self, user_id: str) -> None:
        """Set last_login_at to now."""
        async with self._session_factory() as session:
            await session.execute(
                update(User)
                .where(User.id == user_id)
                .values(last_login_at=datetime.now(UTC))
            )
            await session.commit()
