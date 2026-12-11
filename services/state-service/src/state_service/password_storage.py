"""The stored password hash of a user: replacing it, outright or only while it is unchanged, and
finding the hashes of the older scheme still stored.

Mixed into ``repository.StateRepository`` rather than written in it: that class stands past the
size limits (``tests/size_ratchet_baseline.json``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, update

from state_service.models import User
from state_service.password import OLDER_SCHEME

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class PasswordStorage:
    """The writer of ``users.password_hash``, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def change_password(
        self, user_id: str, new_password_hash: str, *, only_if_current: str | None = None,
    ) -> bool:
        """Store ``new_password_hash`` for the user; returns whether a row took it.

        With ``only_if_current`` the row takes it only while it still holds that hash: a hash
        computed from an earlier read must not undo a password changed since.
        """
        statement = update(User).where(User.id == user_id)
        if only_if_current is not None:
            statement = statement.where(User.password_hash == only_if_current)
        async with self._session_factory() as session:
            taken = (await session.execute(
                statement.values(password_hash=new_password_hash).returning(User.id),
            )).scalar_one_or_none()
            await session.commit()
            return taken is not None

    async def older_scheme_password_hashes(self, after_id: str | None, limit: int) -> list[tuple[str, str]]:
        """Up to ``limit`` accounts, by id and past ``after_id``, whose stored hash is of the older scheme.

        Paged by key rather than by offset: a page the caller has just rewritten stops matching,
        and an offset would then skip as many rows as it rewrote.
        """
        statement = select(User.id, User.password_hash).where(User.password_hash.regexp_match(OLDER_SCHEME))
        if after_id is not None:
            statement = statement.where(User.id > after_id)
        async with self._session_factory() as session:
            rows = await session.execute(statement.order_by(User.id).limit(limit))
            return [(user_id, stored) for user_id, stored in rows.tuples()]
