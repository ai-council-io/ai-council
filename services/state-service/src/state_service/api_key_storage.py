"""The ``api_keys`` rows: issue, validate, list, revoke, and delete the ones already revoked.

A change to one existing key (revoking it, deleting the revoked) is scoped by the key's owner, so a
key id that belongs to someone else is indistinguishable from one that does not exist; validation
finds a key by its hash alone. Mixed into ``repository.StateRepository``, which only assembles the areas.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import Enum

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import joinedload

from state_service.models import (
    APIKey,
    User,
)


class KeyRevocation(Enum):
    """What a revoke found: the caller's live key, the caller's revoked key, or no key of theirs."""

    REVOKED = "revoked"
    ALREADY_REVOKED = "already_revoked"
    NOT_FOUND = "not_found"


logger = logging.getLogger(__name__)


class ApiKeyStorage:
    """The ``api_keys`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def revoke_api_key(self, key_id: str, *, user_id: str) -> KeyRevocation:
        """Deactivate ``user_id``'s key ``key_id``; a key of anyone else's is ``NOT_FOUND``."""
        async with self._session_factory() as session:
            revoked = (await session.execute(
                update(APIKey)
                .where(APIKey.id == key_id, APIKey.user_id == user_id, APIKey.is_active.is_(True))
                .values(is_active=False)
                .returning(APIKey.id),
            )).scalar_one_or_none()
            if revoked is not None:
                await session.commit()
                return KeyRevocation.REVOKED
            owned = (await session.execute(
                select(APIKey.id).where(APIKey.id == key_id, APIKey.user_id == user_id),
            )).scalar_one_or_none()
            return KeyRevocation.ALREADY_REVOKED if owned is not None else KeyRevocation.NOT_FOUND

    async def delete_revoked_api_keys(self, user_id: str) -> int:
        """Delete ``user_id``'s revoked keys for good; returns how many rows the store removed."""
        async with self._session_factory() as session:
            removed = (await session.execute(
                delete(APIKey)
                .where(APIKey.user_id == user_id, APIKey.is_active.is_(False))
                .returning(APIKey.id),
            )).scalars().all()
            await session.commit()
            return len(removed)

    async def create_api_key(
        self,
        user_id: str,
        name: str,
        key_hash: str,
        key_prefix: str,
        company_id: str | None = None,
    ) -> APIKey:
        """Create a new API key (optionally bound to a company — ADR-041 phase 4.3)."""
        async with self._session_factory() as session:
            api_key = APIKey(
                user_id=user_id,
                name=name,
                key_hash=key_hash,
                key_prefix=key_prefix,
                company_id=company_id,
            )
            session.add(api_key)
            await session.commit()
            await session.refresh(api_key)
            logger.info("API key created: id=%s, user=%s", api_key.id, user_id)
            return api_key

    async def validate_api_key(
        self, key_hash: str,
    ) -> tuple[APIKey | None, User | None]:
        """Validate an API key hash. Returns (key, user) or (None, None).

        Updates last_used_at on successful validation.
        Checks is_active and expires_at.
        """
        async with self._session_factory() as session:
            stmt = (
                select(APIKey)
                .options(joinedload(APIKey.user))
                .where(
                    APIKey.key_hash == key_hash,
                    APIKey.is_active.is_(True),
                )
            )
            result = await session.execute(stmt)
            api_key = result.scalar_one_or_none()

            if api_key is None:
                return None, None

            # Check expiration
            if api_key.expires_at and api_key.expires_at < datetime.now(UTC):
                return None, None

            # Check user is active
            if not api_key.user.is_active:
                return None, None

            # Update last_used_at
            await session.execute(
                update(APIKey)
                .where(APIKey.id == api_key.id)
                .values(last_used_at=datetime.now(UTC))
            )
            await session.commit()

            return api_key, api_key.user

    async def list_api_keys(self, user_id: str) -> Sequence[APIKey]:
        """List all API keys for a user."""
        async with self._session_factory() as session:
            stmt = (
                select(APIKey)
                .where(APIKey.user_id == user_id)
                .order_by(APIKey.created_at.desc())
            )
            result = await session.execute(stmt)
            return result.scalars().all()

    async def revoke_all_api_keys(self, user_id: str) -> int:
        """Deactivate all API keys for a user. Returns count revoked."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(APIKey)
                .where(APIKey.user_id == user_id, APIKey.is_active.is_(True))
                .values(is_active=False)
            )
            await session.commit()
            return result.rowcount  # type: ignore[attr-defined]
