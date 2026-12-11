"""Integration tests for user_oauth_token repository methods (T1.5.b, ADR-024)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.connection_storage import StoredToken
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
            name="Forge user",
            password_hash="x",
            role="user",
        ),
    )
    return user.id


@pytest.mark.integration
class TestUserOAuthTokenRepo:
    def test_get_returns_none_when_absent(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        row = event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "gitlab"),
        )
        assert row is None

    def test_upsert_insert_path_round_trip(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        expires = datetime.now(UTC) + timedelta(hours=1)

        row = event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="gitlab",
                token=StoredToken(
                    access_token_enc=b"enc-access",
                    refresh_token_enc=b"enc-refresh",
                    expires_at=expires,
                    scopes=["read_api", "write_repository"],
                ),
            ),
        )
        assert row.access_token_enc == b"enc-access"
        assert row.refresh_token_enc == b"enc-refresh"
        assert row.scopes == ["read_api", "write_repository"]
        assert row.created_at is not None
        assert row.updated_at is not None

        fetched = event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "gitlab"),
        )
        assert fetched is not None
        assert fetched.access_token_enc == b"enc-access"

    def test_upsert_update_path_replaces_token_bytes_and_scopes(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)

        event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="gitlab",
                token=StoredToken(
                    access_token_enc=b"v1-access",
                    refresh_token_enc=b"v1-refresh",
                    expires_at=None,
                    scopes=["read_api"],
                ),
            ),
        )
        event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="gitlab",
                token=StoredToken(
                    access_token_enc=b"v2-access",
                    refresh_token_enc=b"v2-refresh",
                    expires_at=None,
                    scopes=["read_api", "write_repository"],
                ),
            ),
        )

        row = event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "gitlab"),
        )
        assert row is not None
        assert row.access_token_enc == b"v2-access"
        assert row.refresh_token_enc == b"v2-refresh"
        assert row.scopes == ["read_api", "write_repository"]

    def test_upsert_accepts_none_refresh_token(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """GitHub App flow has no refresh token — column is nullable."""
        user_id = _seed_user(repo, event_loop)
        row = event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="github",
                token=StoredToken(
                    access_token_enc=b"ghs_xxx",
                    refresh_token_enc=None,
                    expires_at=None,
                    scopes=[],
                ),
            ),
        )
        assert row.refresh_token_enc is None

    def test_delete_returns_true_when_row_existed(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="gitlab",
                token=StoredToken(
                    access_token_enc=b"x",
                    refresh_token_enc=None,
                    expires_at=None,
                    scopes=[],
                ),
            ),
        )
        deleted = event_loop.run_until_complete(
            repo.delete_user_oauth_token(user_id, "gitlab"),
        )
        assert deleted is True
        row = event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "gitlab"),
        )
        assert row is None

    def test_delete_returns_false_when_absent(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = _seed_user(repo, event_loop)
        deleted = event_loop.run_until_complete(
            repo.delete_user_oauth_token(user_id, "gitlab"),
        )
        assert deleted is False

    def test_isolation_by_user_and_provider(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """(user_id, provider) is the composite key — GitLab and GitHub rows coexist."""
        user_id = _seed_user(repo, event_loop)
        event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="gitlab",
                token=StoredToken(access_token_enc=b"glab", refresh_token_enc=None, expires_at=None, scopes=[]),
            ),
        )
        event_loop.run_until_complete(
            repo.upsert_user_oauth_token(
                user_id=user_id, provider="github",
                token=StoredToken(access_token_enc=b"ghub", refresh_token_enc=None, expires_at=None, scopes=[]),
            ),
        )

        gl = event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "gitlab"),
        )
        gh = event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "github"),
        )
        assert gl is not None and gl.access_token_enc == b"glab"
        assert gh is not None and gh.access_token_enc == b"ghub"

        # Deleting one does not affect the other.
        assert event_loop.run_until_complete(
            repo.delete_user_oauth_token(user_id, "gitlab"),
        ) is True
        assert event_loop.run_until_complete(
            repo.get_user_oauth_token(user_id, "github"),
        ) is not None
