"""A password hash is replaced only while the row still holds the hash the replacement was made from.

A login computes the replacement from a hash it read earlier. A password changed between that
read and the write must survive, and what the WHERE clause matches is only provable against the
real table. The servicer side is held by
`tests/unit/test_state_service/test_a_login_replaces_a_hash_of_the_older_scheme.py`.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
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


def _user_holding(repo: StateRepository, loop: asyncio.AbstractEventLoop, stored: str) -> str:
    user = _run(loop, repo.create_user(
        email=f"u-{uuid.uuid4()}@test.local", name="U", password_hash=stored, role="user",
    ))
    return user.id


def _stored(repo: StateRepository, loop: asyncio.AbstractEventLoop, user_id: str) -> str:
    return _run(loop, repo.get_user(user_id)).password_hash


def test_the_hash_is_replaced_while_the_row_still_holds_the_one_it_was_made_from(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    user = _user_holding(repo, event_loop, "read-at-login")

    taken = _run(event_loop, repo.change_password(user, "replacement", only_if_current="read-at-login"))

    assert taken is True
    assert _stored(repo, event_loop, user) == "replacement"


def test_a_password_changed_since_the_read_survives_the_replacement(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    user = _user_holding(repo, event_loop, "changed-since")

    taken = _run(event_loop, repo.change_password(user, "replacement", only_if_current="read-at-login"))

    assert taken is False
    assert _stored(repo, event_loop, user) == "changed-since"
    # Control: the same write without the condition is the one that replaces it.
    assert _run(event_loop, repo.change_password(user, "replacement")) is True
    assert _stored(repo, event_loop, user) == "replacement"


def test_only_the_named_users_row_takes_the_hash(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    named = _user_holding(repo, event_loop, "the-same-hash")
    other = _user_holding(repo, event_loop, "the-same-hash")

    assert _run(event_loop, repo.change_password(named, "replacement", only_if_current="the-same-hash")) is True

    assert _stored(repo, event_loop, named) == "replacement"
    assert _stored(repo, event_loop, other) == "the-same-hash"


def test_a_user_that_does_not_exist_takes_nothing(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    bystander = _user_holding(repo, event_loop, "untouched")

    assert _run(event_loop, repo.change_password(str(uuid.uuid4()), "replacement")) is False

    assert _stored(repo, event_loop, bystander) == "untouched"
