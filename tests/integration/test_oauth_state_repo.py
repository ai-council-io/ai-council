"""Integration tests for oauth_state repository methods (T1.5.e.ii, ADR-024)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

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
            name="OAuth state user",
            password_hash="x",
            role="user",
        ),
    )
    return user.id


@pytest.mark.integration
class TestOAuthStateRepo:
    def test_create_then_consume_round_trip(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        created = event_loop.run_until_complete(
            repo.create_oauth_state(
                state="nonce-abc",
                user_id=user_id,
                provider="gitlab",
                pkce_verifier="verifier-xy",
            ),
        )
        assert created.consumed_at is None

        consumed = event_loop.run_until_complete(
            repo.consume_oauth_state("nonce-abc"),
        )
        assert consumed is not None
        assert consumed.user_id == user_id
        assert consumed.provider == "gitlab"
        assert consumed.pkce_verifier == "verifier-xy"
        assert consumed.consumed_at is not None

    def test_replay_second_consume_returns_none(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Replay protection: second consume on the same state is None."""
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.create_oauth_state(
                state="nonce-xyz", user_id=user_id, provider="gitlab",
                pkce_verifier=None,
            ),
        )
        first = event_loop.run_until_complete(
            repo.consume_oauth_state("nonce-xyz"),
        )
        second = event_loop.run_until_complete(
            repo.consume_oauth_state("nonce-xyz"),
        )
        assert first is not None
        assert second is None

    def test_consume_unknown_state_returns_none(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        row = event_loop.run_until_complete(
            repo.consume_oauth_state("was-never-created"),
        )
        assert row is None

    def test_null_pkce_verifier_accepted(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """GitHub App flow omits PKCE — nullable column in migration 007."""
        user_id = _seed_user(repo, event_loop)
        created = event_loop.run_until_complete(
            repo.create_oauth_state(
                state="gh-nonce",
                user_id=user_id,
                provider="github",
                pkce_verifier=None,
            ),
        )
        assert created.pkce_verifier is None
        consumed = event_loop.run_until_complete(
            repo.consume_oauth_state("gh-nonce"),
        )
        assert consumed is not None
        assert consumed.pkce_verifier is None

    def test_empty_string_pkce_is_stored_as_null(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Repo coerces empty verifier → NULL (avoids `""` vs NULL confusion)."""
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.create_oauth_state(
                state="empty-pkce",
                user_id=user_id,
                provider="gitlab",
                pkce_verifier="",
            ),
        )
        consumed = event_loop.run_until_complete(
            repo.consume_oauth_state("empty-pkce"),
        )
        assert consumed is not None
        assert consumed.pkce_verifier is None

    def test_isolation_between_states(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Each state nonce consumes independently."""
        user_id = _seed_user(repo, event_loop)
        for nonce in ("a", "b", "c"):
            event_loop.run_until_complete(
                repo.create_oauth_state(
                    state=nonce, user_id=user_id, provider="gitlab",
                    pkce_verifier=f"verifier-{nonce}",
                ),
            )
        for nonce in ("a", "b", "c"):
            row = event_loop.run_until_complete(
                repo.consume_oauth_state(nonce),
            )
            assert row is not None
            assert row.state == nonce
