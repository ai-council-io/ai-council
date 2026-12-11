"""The writers and readers of ``project_friendships`` (ADR-051): an unordered pair of projects."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from state_service.canonical_ids import _canonical_uuid
from state_service.models import (
    Project,
    ProjectFriendship,
)

logger = logging.getLogger(__name__)


def _ordered_pair(first: str, second: str) -> tuple[str, str]:
    """Canonically order a pair of project ids (``a < b``), see ProjectFriendship."""
    a, b = _canonical_uuid(first), _canonical_uuid(second)
    return (a, b) if a < b else (b, a)


class FriendshipStorage:
    """The ``project_friendships`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def add_friendly_project(self, project_id: str, friend_id: str) -> bool:
        """Link two projects as friends (symmetric, order-insensitive).

        Returns:
            True when the pair was created, False when the two projects were
            already friends (the servicer maps that to ALREADY_EXISTS).

        Raises:
            ValueError: either id is not a UUID.
            IntegrityError: either project does not exist (FK violation).
        """
        a, b = _ordered_pair(project_id, friend_id)
        async with self._session_factory() as session:
            session.add(ProjectFriendship(project_a_id=a, project_b_id=b))
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                # A duplicate and a dangling FK both surface as IntegrityError;
                # only the pair's presence tells them apart (and it also
                # settles the concurrent-insert race benignly).
                if await self._friendship_exists(session, a, b):
                    return False
                raise
            logger.info("Friendly projects linked: %s <-> %s", a, b)
            return True

    async def remove_friendly_project(self, project_id: str, friend_id: str) -> bool:
        """Unlink two projects; returns False when they were not friends."""
        a, b = _ordered_pair(project_id, friend_id)
        async with self._session_factory() as session:
            result = await session.execute(
                delete(ProjectFriendship).where(
                    ProjectFriendship.project_a_id == a,
                    ProjectFriendship.project_b_id == b,
                ),
            )
            await session.commit()
            removed = result.rowcount > 0  # type: ignore[attr-defined]
            if removed:
                logger.info("Friendly projects unlinked: %s <-> %s", a, b)
            return removed

    async def list_friendly_projects(self, project_id: str) -> Sequence[Project]:
        """List a project's friends — the OTHER side of every pair it is in.

        The canonical ordering means the queried project may sit on either
        side, so both are matched. Repositories are eager-loaded (like
        ``get_project``) so the rows convert to proto without lazy IO.
        """
        pid = _canonical_uuid(project_id)
        async with self._session_factory() as session:
            result = await session.execute(
                select(Project)
                .options(selectinload(Project.repositories))
                .join(
                    ProjectFriendship,
                    or_(
                        and_(
                            ProjectFriendship.project_a_id == pid,
                            ProjectFriendship.project_b_id == Project.id,
                        ),
                        and_(
                            ProjectFriendship.project_b_id == pid,
                            ProjectFriendship.project_a_id == Project.id,
                        ),
                    ),
                )
                .order_by(Project.name.asc(), Project.id.asc()),
            )
            return result.scalars().all()

    @staticmethod
    async def _friendship_exists(session: AsyncSession, a: str, b: str) -> bool:
        return (
            await session.execute(
                select(ProjectFriendship.project_a_id).where(
                    ProjectFriendship.project_a_id == a,
                    ProjectFriendship.project_b_id == b,
                ),
            )
        ).scalar_one_or_none() is not None
