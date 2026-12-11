"""One's own API keys on PostgreSQL: a revoke touches only the caller's key, and a clean-up of
revoked keys removes only the caller's revoked ones.

The servicer and the gateway are tested against stand-ins (``tests/unit/test_state_service/
test_api_key_servicer.py``, ``tests/unit/api_gateway/routes/test_profile.py``); what the WHERE
clauses actually match is only provable against the real table, so it is pinned here.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.api_key_storage import KeyRevocation
from state_service.models import Base
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:{postgres_container.password}"
        f"@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    yield StateRepository(event_loop.run_until_complete(_setup()))

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _run(loop: asyncio.AbstractEventLoop, coro: Any) -> Any:  # noqa: ANN401
    return loop.run_until_complete(coro)


def _user(repo: StateRepository, loop: asyncio.AbstractEventLoop) -> str:
    user = _run(loop, repo.create_user(
        email=f"u-{uuid.uuid4()}@test.local", name="U", password_hash="x", role="user",
    ))
    return user.id


def _key(repo: StateRepository, loop: asyncio.AbstractEventLoop, user_id: str, name: str) -> tuple[str, str]:
    raw = f"aic_{uuid.uuid4().hex}"
    digest = hashlib.sha256(raw.encode()).hexdigest()
    key = _run(loop, repo.create_api_key(user_id=user_id, name=name, key_hash=digest, key_prefix=raw[:8]))
    return key.id, digest


def _listing(repo: StateRepository, loop: asyncio.AbstractEventLoop, user_id: str) -> dict[str, bool]:
    return {k.name: k.is_active for k in _run(loop, repo.list_api_keys(user_id))}


class TestRevoke:
    def test_another_users_key_is_not_found_and_stays_live(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner, stranger = _user(repo, event_loop), _user(repo, event_loop)
        key_id, digest = _key(repo, event_loop, owner, "laptop")

        outcome = _run(event_loop, repo.revoke_api_key(key_id, user_id=stranger))

        assert outcome is KeyRevocation.NOT_FOUND
        assert _listing(repo, event_loop, owner) == {"laptop": True}
        found, _ = _run(event_loop, repo.validate_api_key(digest))
        assert found is not None, "the owner's key still authenticates"

    def test_ones_own_key_is_revoked_once_and_then_reported_as_already_revoked(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _user(repo, event_loop)
        key_id, digest = _key(repo, event_loop, owner, "laptop")

        assert _run(event_loop, repo.revoke_api_key(key_id, user_id=owner)) is KeyRevocation.REVOKED
        assert _run(event_loop, repo.revoke_api_key(key_id, user_id=owner)) is KeyRevocation.ALREADY_REVOKED
        found, _ = _run(event_loop, repo.validate_api_key(digest))
        assert found is None


class TestDeleteRevoked:
    def test_only_the_callers_revoked_keys_go(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        me, other = _user(repo, event_loop), _user(repo, event_loop)
        _key(repo, event_loop, me, "live")
        old_a, _ = _key(repo, event_loop, me, "old-a")
        old_b, _ = _key(repo, event_loop, me, "old-b")
        theirs, _ = _key(repo, event_loop, other, "theirs-old")
        for key_id, owner in ((old_a, me), (old_b, me), (theirs, other)):
            _run(event_loop, repo.revoke_api_key(key_id, user_id=owner))

        deleted = _run(event_loop, repo.delete_revoked_api_keys(me))

        assert deleted == 2
        assert _listing(repo, event_loop, me) == {"live": True}
        assert _listing(repo, event_loop, other) == {"theirs-old": False}, "another user's history stays"

    def test_nothing_revoked_deletes_nothing(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        me = _user(repo, event_loop)
        _key(repo, event_loop, me, "live")

        assert _run(event_loop, repo.delete_revoked_api_keys(me)) == 0
        assert _listing(repo, event_loop, me) == {"live": True}
