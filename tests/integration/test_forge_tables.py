"""Integration tests for forge OAuth/installation/state/push-cache tables (T1.1, ADR-024).

Two levels of coverage:

1. Model shape via ``Base.metadata.create_all`` — round-trip insert/select for every
   column, verifies defaults, cascade behaviour, and the CHECK constraint on
   ``provider``.
2. Alembic migration roundtrip — ``upgrade head → downgrade 006 → upgrade head``
   against a real Postgres testcontainer, confirming 007 is idempotent and
   cleanly reversible.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from state_service.models import (
    AuditLog,
    Base,
    ForgeInstallation,
    ForgePushCredentialCache,
    OAuthState,
    User,
    UserOAuthToken,
)
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


def _database_url(container: PostgresContainer) -> str:
    host = container.get_container_host_ip()
    port = container.get_exposed_port(5432)
    user = container.username
    password = container.password
    dbname = container.dbname
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def fresh_db(
    postgres_container: PostgresContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[str, AsyncEngine, async_sessionmaker[Any]], None, None]:
    """Spin up a clean schema backed by ``Base.metadata`` on the shared container."""
    url = _database_url(postgres_container)
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    session_factory = event_loop.run_until_complete(_setup())
    yield url, engine, session_factory

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


@pytest.mark.integration
class TestForgeTableModels:
    def test_roundtrip_insert_select(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        now = datetime.now(UTC)

        async def run() -> None:
            async with session_factory() as session:
                session.add(
                    User(
                        id=user_id,
                        email=f"forge-{user_id[:8]}@example.test",
                        name="Forge user",
                        password_hash="x",
                        role="user",
                    ),
                )
                await session.flush()
                session.add(
                    UserOAuthToken(
                        user_id=user_id,
                        provider="gitlab",
                        access_token_enc=b"\x01\x02enc-access",
                        refresh_token_enc=b"\x03enc-refresh",
                        expires_at=now + timedelta(hours=1),
                        scopes=["read_api", "write_repository"],
                    ),
                )
                session.add(
                    ForgeInstallation(
                        user_id=user_id,
                        provider="github",
                        installation_id="987654",
                        repos=[{"id": 1, "full_name": "acme/alpha"}],
                    ),
                )
                session.add(
                    OAuthState(
                        state="state-xyz-001",
                        user_id=user_id,
                        provider="gitlab",
                        pkce_verifier="verifier-123",
                    ),
                )
                session.add(
                    ForgePushCredentialCache(
                        user_id=user_id,
                        repo_id="gitlab/1",
                        short_token_enc=b"short-token-enc",
                        expires_at=now + timedelta(minutes=5),
                    ),
                )
                await session.commit()

            async with session_factory() as session:
                token = (
                    await session.execute(
                        select(UserOAuthToken).where(
                            UserOAuthToken.user_id == user_id,
                            UserOAuthToken.provider == "gitlab",
                        ),
                    )
                ).scalar_one()
                assert token.access_token_enc == b"\x01\x02enc-access"
                assert token.refresh_token_enc == b"\x03enc-refresh"
                assert token.scopes == ["read_api", "write_repository"]
                assert token.created_at is not None
                assert token.updated_at is not None

                install = (
                    await session.execute(
                        select(ForgeInstallation).where(
                            ForgeInstallation.user_id == user_id,
                        ),
                    )
                ).scalar_one()
                assert install.provider == "github"
                assert install.installation_id == "987654"
                assert install.repos == [{"id": 1, "full_name": "acme/alpha"}]

                state = (
                    await session.execute(
                        select(OAuthState).where(OAuthState.state == "state-xyz-001"),
                    )
                ).scalar_one()
                assert state.user_id == user_id
                assert state.provider == "gitlab"
                assert state.pkce_verifier == "verifier-123"
                assert state.consumed_at is None

                cache = (
                    await session.execute(
                        select(ForgePushCredentialCache).where(
                            ForgePushCredentialCache.user_id == user_id,
                            ForgePushCredentialCache.repo_id == "gitlab/1",
                        ),
                    )
                ).scalar_one()
                assert cache.short_token_enc == b"short-token-enc"

        event_loop.run_until_complete(run())

    def test_provider_check_constraint_rejects_unknown(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                session.add(
                    User(
                        id=user_id,
                        email=f"bad-{user_id[:8]}@example.test",
                        name="Bad provider",
                        password_hash="x",
                        role="user",
                    ),
                )
                await session.flush()
                session.add(
                    UserOAuthToken(
                        user_id=user_id,
                        provider="no-such-forge",
                        access_token_enc=b"x",
                    ),
                )
                with pytest.raises(IntegrityError):
                    await session.commit()

        event_loop.run_until_complete(run())

    def test_installation_id_unique_per_provider(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_a = str(uuid4())
        user_b = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                session.add(
                    User(
                        id=user_a,
                        email=f"a-{user_a[:8]}@example.test",
                        name="A",
                        password_hash="x",
                        role="user",
                    ),
                )
                session.add(
                    User(
                        id=user_b,
                        email=f"b-{user_b[:8]}@example.test",
                        name="B",
                        password_hash="x",
                        role="user",
                    ),
                )
                await session.flush()
                session.add(
                    ForgeInstallation(
                        user_id=user_a,
                        provider="github",
                        installation_id="duplicate-id",
                        repos=[],
                    ),
                )
                session.add(
                    ForgeInstallation(
                        user_id=user_b,
                        provider="github",
                        installation_id="duplicate-id",
                        repos=[],
                    ),
                )
                with pytest.raises(IntegrityError):
                    await session.commit()

        event_loop.run_until_complete(run())

    def test_cascade_on_user_delete(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, engine, session_factory = fresh_db
        user_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                session.add(
                    User(
                        id=user_id,
                        email=f"cas-{user_id[:8]}@example.test",
                        name="Cascade",
                        password_hash="x",
                        role="user",
                    ),
                )
                await session.flush()
                session.add(
                    UserOAuthToken(
                        user_id=user_id,
                        provider="github",
                        access_token_enc=b"a",
                    ),
                )
                session.add(
                    ForgePushCredentialCache(
                        user_id=user_id,
                        repo_id="r",
                        short_token_enc=b"t",
                        expires_at=datetime.now(UTC) + timedelta(minutes=1),
                    ),
                )
                await session.commit()

            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM users WHERE id = :uid"), {"uid": user_id},
                )

            async with session_factory() as session:
                left_tokens = (
                    await session.execute(
                        select(UserOAuthToken).where(
                            UserOAuthToken.user_id == user_id,
                        ),
                    )
                ).all()
                left_cache = (
                    await session.execute(
                        select(ForgePushCredentialCache).where(
                            ForgePushCredentialCache.user_id == user_id,
                        ),
                    )
                ).all()
                assert left_tokens == []
                assert left_cache == []

        event_loop.run_until_complete(run())


def _reset_public_schema(url: str) -> None:
    """Drop and recreate the ``public`` schema.

    A fresh engine is created per call so asyncpg connections never outlive
    their parent event loop — the alembic CLI we invoke next spins up its
    own ``asyncio.run``.
    """

    async def run() -> None:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DROP SCHEMA public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
        finally:
            await engine.dispose()

    asyncio.run(run())


def _list_tables_sync(url: str) -> set[str]:
    async def run() -> set[str]:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'public'",
                        ),
                    )
                ).scalars().all()
            return set(rows)
        finally:
            await engine.dispose()

    return asyncio.run(run())


_FORGE_TABLES = (
    "user_oauth_token",
    "forge_installation",
    "oauth_state",
    "forge_push_credential_cache",
)


@pytest.mark.integration
class TestForgeCredentialIsAudited:
    """Every change to a forge credential leaves a row in ``audit_log``.

    Forge credentials vanished twice in two days (2026-08-22..23). The
    investigation could bracket the loss to a five-minute window only from the
    orchestrator's poll-failure text changing shape — the database itself held no
    trace, because this was the one credential store writing no audit row. A
    deletion therefore left a database indistinguishable from one where the
    credential had never been saved.

    The secret must never enter the log: `client_secret_enc` is ciphertext, and
    ciphertext in an audit row is still the secret — the log is read by operators
    and travels in backups. `has_secret` answers the only question an
    investigation asks.
    """

    @staticmethod
    async def _seed_user(session_factory: async_sessionmaker[Any], user_id: str) -> None:
        async with session_factory() as session:
            session.add(
                User(
                    id=user_id,
                    email=f"audit-{user_id[:8]}@example.test",
                    name="Audit user",
                    password_hash="x",
                    role="user",
                ),
            )
            await session.commit()

    @staticmethod
    async def _audit_rows(
        session_factory: async_sessionmaker[Any], user_id: str,
    ) -> list[AuditLog]:
        async with session_factory() as session:
            result = await session.execute(
                select(AuditLog)
                .where(AuditLog.entity_type == "forge_credential")
                .where(AuditLog.entity_id.like(f"{user_id}%"))
                .order_by(AuditLog.id),
            )
            return list(result.scalars().all())

    def test_create_update_and_delete_are_each_recorded(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())

        async def run() -> list[AuditLog]:
            await self._seed_user(session_factory, user_id)
            repo = StateRepository(session_factory)
            await repo.upsert_forge_credential(
                user_id=user_id, provider="gitlab",
                client_id="app-1", client_secret_enc=b"cipher-1",
                base_url="https://gl.example.test",
            )
            await repo.upsert_forge_credential(
                user_id=user_id, provider="gitlab",
                client_id="app-2", client_secret_enc=b"cipher-2",
                base_url="https://gl2.example.test",
            )
            assert await repo.delete_forge_credential(user_id, "gitlab") is True
            return await self._audit_rows(session_factory, user_id)

        rows = event_loop.run_until_complete(run())

        assert [r.action for r in rows] == ["create", "update", "delete"]
        assert all(r.entity_id == f"{user_id}:gitlab" for r in rows)
        assert all(r.actor_id == user_id for r in rows)

        create, update, deleted = rows
        assert create.payload_before is None
        assert create.payload_after == {
            "auth_method": "oauth_app",
            "client_id": "app-1", "base_url": "https://gl.example.test", "has_secret": True,
        }
        # The update carries what was replaced — the half an investigation needs.
        assert update.payload_before == {
            "auth_method": "oauth_app",
            "client_id": "app-1", "base_url": "https://gl.example.test", "has_secret": True,
        }
        assert deleted.payload_before == {
            "auth_method": "oauth_app",
            "client_id": "app-2", "base_url": "https://gl2.example.test", "has_secret": True,
        }
        assert deleted.payload_after is None

    def test_the_secret_never_reaches_the_audit_log(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Asserted on the SERIALISED row, not on the keys we remembered to check."""
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        secret = b"super-secret-ciphertext-marker"

        async def run() -> list[AuditLog]:
            await self._seed_user(session_factory, user_id)
            repo = StateRepository(session_factory)
            await repo.upsert_forge_credential(
                user_id=user_id, provider="gitlab",
                client_id="app-1", client_secret_enc=secret,
                base_url="https://gl.example.test",
            )
            await repo.delete_forge_credential(user_id, "gitlab")
            return await self._audit_rows(session_factory, user_id)

        rows = event_loop.run_until_complete(run())

        assert rows
        for row in rows:
            blob = json.dumps({"b": row.payload_before, "a": row.payload_after})
            assert "super-secret" not in blob
            assert secret.decode() not in blob
            assert "client_secret" not in blob

    def test_a_delete_that_removed_nothing_is_not_an_event(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A no-op delete writes nothing: recording it would bury the real ones."""
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())

        async def run() -> tuple[bool, list[AuditLog]]:
            await self._seed_user(session_factory, user_id)
            repo = StateRepository(session_factory)
            removed = await repo.delete_forge_credential(user_id, "gitlab")
            return removed, await self._audit_rows(session_factory, user_id)

        removed, rows = event_loop.run_until_complete(run())

        assert removed is False
        assert rows == []


@pytest.mark.integration
class TestForgeMigrationRoundtrip:
    def test_upgrade_downgrade_upgrade(
        self,
        postgres_container: PostgresContainer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from alembic import command
        from alembic.config import Config
        from state_service import config as state_config

        url = _database_url(postgres_container)
        monkeypatch.setattr(state_config.settings, "database_url", url)

        _reset_public_schema(url)

        migrations_path = str(
            Path(__file__).resolve().parents[2]
            / "services"
            / "state-service"
            / "src"
            / "state_service"
            / "migrations",
        )
        cfg = Config()
        cfg.set_main_option("script_location", migrations_path)

        command.upgrade(cfg, "head")
        tables_head = _list_tables_sync(url)
        for t in _FORGE_TABLES:
            assert t in tables_head, f"expected {t} after upgrade head"
        assert "audit_log" in tables_head

        command.downgrade(cfg, "006")
        tables_at_006 = _list_tables_sync(url)
        for t in _FORGE_TABLES:
            assert t not in tables_at_006, f"expected {t} gone after downgrade 006"
        assert "audit_log" in tables_at_006

        command.upgrade(cfg, "head")
        tables_re_head = _list_tables_sync(url)
        for t in _FORGE_TABLES:
            assert t in tables_re_head, f"expected {t} after re-upgrade"
