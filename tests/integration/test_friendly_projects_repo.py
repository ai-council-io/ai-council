"""Integration tests for the friendly-projects repository layer.

Covers what unit tests cannot: the structural symmetry of the stored pair (a
single row under the ``project_a_id < project_b_id`` CHECK, found from either
side), duplicate detection via the composite primary key, and the FK cascade
that removes a project's friendships along with it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, ProjectFriendship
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
    postgres_container: PostgresContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    session_factory = event_loop.run_until_complete(_setup())
    yield StateRepository(session_factory)

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _seed_owner(repo: StateRepository, loop: asyncio.AbstractEventLoop) -> str:
    user = loop.run_until_complete(
        repo.create_user(
            email=f"owner-{uuid4()}@test", name="Owner",
            password_hash="x", role="admin",
        ),
    )
    return user.id


def _make_project(
    repo: StateRepository, loop: asyncio.AbstractEventLoop, owner_id: str, name: str,
) -> Any:
    return loop.run_until_complete(repo.create_project(name=name, owner_id=owner_id))


@pytest.fixture()
def pair(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> tuple[Any, Any]:
    owner = _seed_owner(repo, event_loop)
    return (
        _make_project(repo, event_loop, owner, "Alpha"),
        _make_project(repo, event_loop, owner, "Beta"),
    )


class TestSymmetry:
    def test_friendship_is_visible_from_both_sides(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        a, b = pair
        assert event_loop.run_until_complete(
            repo.add_friendly_project(a.id, b.id),
        ) is True
        from_a = event_loop.run_until_complete(repo.list_friendly_projects(a.id))
        from_b = event_loop.run_until_complete(repo.list_friendly_projects(b.id))
        assert [p.id for p in from_a] == [b.id]
        assert [p.id for p in from_b] == [a.id]

    def test_reverse_insert_stores_the_same_pair(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        """Adding B→A first must be indistinguishable from adding A→B."""
        a, b = pair
        event_loop.run_until_complete(repo.add_friendly_project(b.id, a.id))
        assert event_loop.run_until_complete(
            repo.add_friendly_project(a.id, b.id),
        ) is False
        from_a = event_loop.run_until_complete(repo.list_friendly_projects(a.id))
        assert [p.id for p in from_a] == [b.id]

    def test_list_never_returns_the_queried_project(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        a, b = pair
        owner = a.owner_id
        c = _make_project(repo, event_loop, owner, "Gamma")
        event_loop.run_until_complete(repo.add_friendly_project(a.id, b.id))
        event_loop.run_until_complete(repo.add_friendly_project(c.id, a.id))
        friends = event_loop.run_until_complete(repo.list_friendly_projects(a.id))
        assert sorted(p.name for p in friends) == ["Beta", "Gamma"]
        assert a.id not in {p.id for p in friends}

    def test_list_eager_loads_repositories(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        """Detached rows must convert to proto without lazy IO."""
        a, b = pair
        event_loop.run_until_complete(
            repo.add_repository(b.id, provider="local", local_path="/projects/beta"),
        )
        event_loop.run_until_complete(repo.add_friendly_project(a.id, b.id))
        friends = event_loop.run_until_complete(repo.list_friendly_projects(a.id))
        assert [r.local_path for r in friends[0].repositories] == ["/projects/beta"]


class TestAddAndRemove:
    def test_duplicate_returns_false(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        a, b = pair
        assert event_loop.run_until_complete(
            repo.add_friendly_project(a.id, b.id),
        ) is True
        assert event_loop.run_until_complete(
            repo.add_friendly_project(a.id, b.id),
        ) is False

    def test_unknown_project_raises_integrity_error(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        """A dangling FK must not be swallowed as "already friends"."""
        a, _ = pair
        with pytest.raises(IntegrityError):
            event_loop.run_until_complete(
                repo.add_friendly_project(a.id, str(uuid4())),
            )

    def test_remove_is_order_insensitive(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        a, b = pair
        event_loop.run_until_complete(repo.add_friendly_project(a.id, b.id))
        assert event_loop.run_until_complete(
            repo.remove_friendly_project(b.id, a.id),
        ) is True
        assert event_loop.run_until_complete(repo.list_friendly_projects(a.id)) == []

    def test_remove_missing_pair_returns_false(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        a, b = pair
        assert event_loop.run_until_complete(
            repo.remove_friendly_project(a.id, b.id),
        ) is False

    def test_malformed_uuid_raises_value_error(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        with pytest.raises(ValueError, match="badly formed"):
            event_loop.run_until_complete(
                repo.add_friendly_project("not-a-uuid", str(uuid4())),
            )


class TestCanonicalOrderingConstraint:
    def test_unordered_row_is_rejected_by_the_check(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        """The (min, max) ordering is enforced by the DB, not only by the writer.

        This is what makes symmetry structural: no code path — migration,
        psql, a future repository method — can create the mirrored second row
        that would let the two directions drift.
        """
        a, b = pair
        low, high = sorted([a.id, b.id])

        async def _insert_unordered() -> None:
            async with repo._session_factory() as session:  # noqa: SLF001 — DDL-level probe
                session.add(ProjectFriendship(project_a_id=high, project_b_id=low))
                await session.commit()

        with pytest.raises(IntegrityError, match="ck_project_friendships_ordered"):
            event_loop.run_until_complete(_insert_unordered())


class TestCascade:
    def test_project_delete_removes_its_friendships(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        a, b = pair
        event_loop.run_until_complete(repo.add_friendly_project(a.id, b.id))
        event_loop.run_until_complete(repo.delete_project(b.id))
        assert event_loop.run_until_complete(repo.list_friendly_projects(a.id)) == []

    def test_cascade_fires_from_either_side_of_the_pair(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        pair: tuple[Any, Any],
    ) -> None:
        """The canonical ordering puts a project on an arbitrary side — both cascade."""
        a, b = pair
        event_loop.run_until_complete(repo.add_friendly_project(a.id, b.id))
        event_loop.run_until_complete(repo.delete_project(a.id))
        assert event_loop.run_until_complete(repo.list_friendly_projects(b.id)) == []
