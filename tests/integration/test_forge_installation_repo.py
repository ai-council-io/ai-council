"""Integration tests for forge_installation repository (T1.5.e.iv.b.1, ADR-024)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy import text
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
    postgres_container: PostgresContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname
    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"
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


def _seed_user(
    repo: StateRepository,
    event_loop: asyncio.AbstractEventLoop,
) -> str:
    user = event_loop.run_until_complete(
        repo.create_user(
            email=f"u-{uuid4().hex[:8]}@forge.test",
            name="Forge install user",
            password_hash="x",
            role="user",
        ),
    )
    return user.id


@pytest.mark.integration
class TestForgeInstallationRepo:
    def test_upsert_insert_path(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        row = event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id,
                provider="github",
                installation_id="gh-inst-42",
                repos=[{"id": 1, "full_name": "acme/alpha"}],
            ),
        )
        assert row.installation_id == "gh-inst-42"
        assert row.repos == [{"id": 1, "full_name": "acme/alpha"}]

    def test_upsert_update_replaces_user_and_repos(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Same (provider, installation_id) reappears — row updates in place."""
        user_a = _seed_user(repo, event_loop)
        user_b = _seed_user(repo, event_loop)

        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_a, provider="github",
                installation_id="gh-inst-7",
                repos=[{"id": 1}],
            ),
        )
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_b, provider="github",
                installation_id="gh-inst-7",
                repos=[{"id": 1}, {"id": 2}],
            ),
        )

        rows_a = event_loop.run_until_complete(
            repo.list_forge_installations(user_a, "github"),
        )
        rows_b = event_loop.run_until_complete(
            repo.list_forge_installations(user_b, "github"),
        )
        assert rows_a == []
        assert len(rows_b) == 1
        assert rows_b[0].installation_id == "gh-inst-7"
        assert rows_b[0].repos == [{"id": 1}, {"id": 2}]

    def test_list_returns_user_installations_in_created_at_order(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id, provider="github",
                installation_id="a", repos=[],
            ),
        )
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id, provider="github",
                installation_id="b", repos=[],
            ),
        )
        rows = event_loop.run_until_complete(
            repo.list_forge_installations(user_id, "github"),
        )
        assert [r.installation_id for r in rows] == ["a", "b"]

    def test_list_scopes_by_user_and_provider(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        # Different provider doesn't show up (also — GitLab installations
        # aren't a thing but the schema allows it; filter by provider
        # protects that contract).
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id, provider="github",
                installation_id="ins-1", repos=[],
            ),
        )
        gitlab = event_loop.run_until_complete(
            repo.list_forge_installations(user_id, "gitlab"),
        )
        github = event_loop.run_until_complete(
            repo.list_forge_installations(user_id, "github"),
        )
        assert gitlab == []
        assert len(github) == 1

    def test_delete_returns_true_when_existed(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id, provider="github",
                installation_id="to-delete", repos=[],
            ),
        )
        deleted = event_loop.run_until_complete(
            repo.delete_forge_installation("github", "to-delete"),
        )
        assert deleted is True
        remaining = event_loop.run_until_complete(
            repo.list_forge_installations(user_id, "github"),
        )
        assert remaining == []

    def test_delete_returns_false_when_absent(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        deleted = event_loop.run_until_complete(
            repo.delete_forge_installation("github", "never-existed"),
        )
        assert deleted is False

    def test_cascade_on_user_delete(
        self,
        repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        postgres_container: PostgresContainer,
    ) -> None:
        """Migration-007 FK is ON DELETE CASCADE — dropping user wipes installations."""
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id, provider="github",
                installation_id="cas-inst", repos=[],
            ),
        )

        host = postgres_container.get_container_host_ip()
        port = postgres_container.get_exposed_port(5432)
        url = (
            f"postgresql+asyncpg://{postgres_container.username}:"
            f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
        )

        async def _delete_user() -> None:
            engine = create_async_engine(url, echo=False)
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        text("DELETE FROM users WHERE id = :uid"), {"uid": user_id},
                    )
            finally:
                await engine.dispose()

        event_loop.run_until_complete(_delete_user())
        remaining = event_loop.run_until_complete(
            repo.list_forge_installations(user_id, "github"),
        )
        assert remaining == []


@pytest.mark.integration
class TestFindForgeInstallations:
    """``find_forge_installations`` answers for the given ids across users (ADR-172)."""

    def test_names_the_recorded_among_the_ids_whoever_recorded_them(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_a = _seed_user(repo, event_loop)
        user_b = _seed_user(repo, event_loop)
        for user_id, provider, installation_id in (
            (user_a, "github", "101"),
            (user_b, "github", "102"),
            # The same id under another provider is another installation.
            (user_a, "gitlab", "103"),
            # Recorded, and not asked about.
            (user_b, "github", "104"),
        ):
            event_loop.run_until_complete(
                repo.upsert_forge_installation(
                    user_id=user_id, provider=provider,
                    installation_id=installation_id, repos=[],
                ),
            )

        rows = event_loop.run_until_complete(
            repo.find_forge_installations("github", ["101", "102", "103", "999"]),
        )

        assert sorted((r.installation_id, r.user_id) for r in rows) == [
            ("101", user_a), ("102", user_b),
        ]

    def test_no_ids_find_nothing_rather_than_everything(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.upsert_forge_installation(
                user_id=user_id, provider="github", installation_id="201", repos=[],
            ),
        )

        rows = event_loop.run_until_complete(repo.find_forge_installations("github", []))

        assert rows == []
