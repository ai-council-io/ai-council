"""The upgrade pass leaves no hash of the older scheme in `users`, and overwrites no password changed meanwhile.

What the pass selects (`~` over the older scheme's pattern, by key, in pages) and what its
conditional write matches are only provable against the real table. The pass's own cost per
row and the login over a wrapped value are held by
`tests/unit/test_state_service/test_an_older_hash_is_wrapped_in_scrypt.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import uuid
from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service import password_rewrap
from state_service.models import Base, User
from state_service.password import OLDER_SCHEME, hash_password, verify_password
from state_service.repository import StateRepository

from tests.scale_profile import HEADROOM, USERS_ON_THE_INSTALLATION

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


def _older_scheme(password: str) -> str:
    """What `hash_password` stored before ADR-231, written out without the product's code."""
    salt = secrets.token_hex(16)
    return f"{salt}${hashlib.sha256((salt + password).encode()).hexdigest()}"


def _users_holding(repo: StateRepository, loop: asyncio.AbstractEventLoop, hashes: list[str]) -> list[str]:
    ids = [str(uuid.uuid4()) for _ in hashes]
    rows = [
        {"id": user_id, "email": f"u-{user_id}@test.local", "name": "U", "password_hash": stored, "role": "user"}
        for user_id, stored in zip(ids, hashes, strict=True)
    ]

    async def _insert() -> None:
        async with repo._session_factory() as session:  # noqa: SLF001 — the test fills the table in one write
            await session.execute(insert(User), rows)
            await session.commit()

    _run(loop, _insert())
    return ids


def _stored(repo: StateRepository, loop: asyncio.AbstractEventLoop, user_id: str) -> str:
    return _run(loop, repo.get_user(user_id)).password_hash


def _older_rows_left(repo: StateRepository, loop: asyncio.AbstractEventLoop) -> int:
    async def _count() -> int:
        async with repo._session_factory() as session:  # noqa: SLF001
            statement = select(func.count()).select_from(User).where(User.password_hash.regexp_match(OLDER_SCHEME))
            return (await session.execute(statement)).scalar_one()

    return _run(loop, _count())


def test_every_older_hash_is_wrapped_and_verifies_its_own_password(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    passwords = [f"password {n}" for n in range(5)]
    older = _users_holding(repo, event_loop, [_older_scheme(p) for p in passwords])
    current_hash = hash_password("current")
    current, empty = _users_holding(repo, event_loop, [current_hash, ""])

    done = _run(event_loop, password_rewrap.wrap_older_password_hashes(repo, batch=2))

    assert done == password_rewrap.WrapPass(wrapped=5, not_as_read=0)
    assert _older_rows_left(repo, event_loop) == 0
    for user_id, password in zip(older, passwords, strict=True):
        stored = _stored(repo, event_loop, user_id)
        assert stored.startswith("scrypt-sha256$"), stored
        assert verify_password(password, stored)
        assert not verify_password(password + "!", stored)
    assert _stored(repo, event_loop, current) == current_hash
    assert _stored(repo, event_loop, empty) == ""


def test_a_password_changed_while_the_pass_hashed_its_row_is_kept(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _older_scheme("before")
    changed, untouched = _users_holding(repo, event_loop, [before, _older_scheme("other")])
    after = hash_password("after")
    hashing = password_rewrap.in_a_hashing_thread

    async def _owner_changes_it_meanwhile(work: Callable[[str], str], stored: str) -> str:
        wrapped = await hashing(work, stored)
        if stored == before:
            assert await repo.change_password(changed, after)
        return wrapped

    monkeypatch.setattr(password_rewrap, "in_a_hashing_thread", _owner_changes_it_meanwhile)

    done = _run(event_loop, password_rewrap.wrap_older_password_hashes(repo))

    assert done == password_rewrap.WrapPass(wrapped=1, not_as_read=1)
    assert _stored(repo, event_loop, changed) == after
    assert verify_password("after", _stored(repo, event_loop, changed))
    assert verify_password("other", _stored(repo, event_loop, untouched))


def test_ten_times_the_users_of_the_largest_installation_are_all_wrapped_in_bounded_pages(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The volume here is the table's, not scrypt's: the wrapping is made cheap, so what is held is
    that the pages cover every row once and none holds more than a page."""
    users = HEADROOM * USERS_ON_THE_INSTALLATION
    older = [_older_scheme(str(n)) for n in range(users)]
    _users_holding(repo, event_loop, older)
    monkeypatch.setattr(password_rewrap, "wrap_older_hash", lambda stored: "cheap$" + stored[:40])
    pages: list[int] = []
    reading = repo.older_scheme_password_hashes

    async def _counted(after_id: str, limit: int) -> list[tuple[str, str]]:
        rows = await reading(after_id, limit)
        pages.append(len(rows))
        return rows

    monkeypatch.setattr(repo, "older_scheme_password_hashes", _counted)

    done = _run(event_loop, password_rewrap.wrap_older_password_hashes(repo, batch=100))

    assert done == password_rewrap.WrapPass(wrapped=users, not_as_read=0)
    assert _older_rows_left(repo, event_loop) == 0
    assert sum(pages) == users
    assert max(pages) == 100
    assert re.fullmatch(OLDER_SCHEME, older[0])
