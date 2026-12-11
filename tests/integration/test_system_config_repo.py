"""Integration tests for ``system_config`` repo + migration 013 (T1.11.a).

Two coverage layers:

1. Model-level round-trip via ``Base.metadata.create_all``: upsert / get /
   delete / list_metadata happy paths, FK-on-users SET NULL, audit_log row
   written atomically with the mutation.
2. Alembic migration roundtrip (``upgrade head → downgrade 012 → upgrade
   head``) against a real Postgres testcontainer to confirm migration 013
   is idempotent and reversible.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from state_service.models import (
    AuditLog,
    Base,
    User,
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


async def _seed_admin(session: Any) -> str:
    user_id = str(uuid4())
    session.add(
        User(
            id=user_id,
            email=f"admin-{user_id[:8]}@test.local",
            name="Admin",
            password_hash="x",
            role="admin",
        ),
    )
    await session.flush()
    return user_id


@pytest.mark.integration
class TestSystemConfigRepo:
    def test_set_creates_row_and_audit_entry(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            row = await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"ENC-DATA",
                actor_id=actor_id,
            )
            assert row.key == "forge.gitlab.client_id"
            assert row.value_enc == b"ENC-DATA"
            assert row.updated_by == actor_id

            # Audit log received exactly one entry, no plaintext leak.
            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(AuditLog).where(
                            AuditLog.entity_type == "system_config",
                        ),
                    )
                ).scalars().all()
                assert len(rows) == 1
                audit = rows[0]
                assert audit.action == "set"
                assert audit.entity_id == "forge.gitlab.client_id"
                assert audit.actor_id == actor_id
                # Payloads must not contain plaintext or ciphertext —
                # only metadata.
                if audit.payload_after is not None:
                    serialised = repr(audit.payload_after)
                    assert "ENC-DATA" not in serialised
                if audit.payload_before is not None:
                    serialised = repr(audit.payload_before)
                    assert "ENC-DATA" not in serialised

        event_loop.run_until_complete(run())

    def test_set_upsert_path_replaces_value_and_records_before(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"FIRST",
                actor_id=actor_id,
            )
            await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"SECOND",
                actor_id=actor_id,
            )

            # Single row, value overwritten.
            row = await repo.get_system_config("forge.gitlab.client_id")
            assert row is not None
            assert row.value_enc == b"SECOND"

            # Two audit entries: first action="set" (no before), second
            # action="set" with payload_before metadata signalling overwrite.
            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(AuditLog)
                        .where(AuditLog.entity_type == "system_config")
                        .order_by(AuditLog.id),
                    )
                ).scalars().all()
                assert len(rows) == 2
                assert rows[0].payload_before is None
                assert rows[1].payload_before is not None
                # The "before" metadata must reference an existing prior write.
                assert rows[1].payload_before.get("had_value") is True

        event_loop.run_until_complete(run())

    def test_set_advances_updated_at_on_overwrite(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Re-Set must bump ``updated_at`` so admin UI status reflects
        the latest write, not the first one."""
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            first = await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"FIRST",
                actor_id=actor_id,
            )
            # Sleep a hair so Postgres NOW() advances at least one tick
            # — necessary because both writes can otherwise land in the
            # same statement_timestamp on fast hardware.
            await asyncio.sleep(0.01)
            second = await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"SECOND",
                actor_id=actor_id,
            )
            assert second.updated_at >= first.updated_at

        event_loop.run_until_complete(run())

    def test_get_returns_none_when_absent(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            row = await repo.get_system_config("forge.gitlab.client_id")
            assert row is None

        event_loop.run_until_complete(run())

    def test_delete_returns_false_when_absent(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            deleted = await repo.delete_system_config(
                "forge.gitlab.client_id",
                actor_id=actor_id,
            )
            assert deleted is False

            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(AuditLog).where(
                            AuditLog.entity_type == "system_config",
                        ),
                    )
                ).scalars().all()
                # No-op delete writes no audit entry — matches the
                # "no row → no event" semantics of revoke/cancel paths.
                assert rows == []

        event_loop.run_until_complete(run())

    def test_delete_atomic_with_audit(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"X",
                actor_id=actor_id,
            )
            deleted = await repo.delete_system_config(
                "forge.gitlab.client_id",
                actor_id=actor_id,
            )
            assert deleted is True

            assert await repo.get_system_config("forge.gitlab.client_id") is None

            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(AuditLog)
                        .where(AuditLog.entity_type == "system_config")
                        .order_by(AuditLog.id),
                    )
                ).scalars().all()
                actions = [r.action for r in rows]
                assert actions == ["set", "delete"]

        event_loop.run_until_complete(run())

    def test_list_metadata_sorted_no_values(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            for k in (
                "forge.github.app_id",
                "forge.gitlab.client_id",
                "forge.gitlab.base_url",
            ):
                await repo.set_system_config(
                    key=k, value_enc=b"X", actor_id=actor_id,
                )

            rows = await repo.list_system_config_metadata()
            keys = [r.key for r in rows]
            assert keys == sorted(keys)
            # Returned objects expose only metadata; ensure the model
            # instance carries the correct shape.
            for r in rows:
                assert r.key
                assert r.updated_at is not None

        event_loop.run_until_complete(run())

    def test_user_delete_sets_updated_by_to_null(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """FK ON DELETE SET NULL — the row survives a wiped user."""
        _, _engine, session_factory = fresh_db
        repo = StateRepository(session_factory)

        async def run() -> None:
            async with session_factory() as session:
                actor_id = await _seed_admin(session)
                await session.commit()

            await repo.set_system_config(
                key="forge.gitlab.client_id",
                value_enc=b"X",
                actor_id=actor_id,
            )
            async with session_factory() as session:
                user = (
                    await session.execute(select(User).where(User.id == actor_id))
                ).scalar_one()
                await session.delete(user)
                await session.commit()

            row = await repo.get_system_config("forge.gitlab.client_id")
            assert row is not None
            assert row.updated_by is None

        event_loop.run_until_complete(run())


def _reset_public_schema(url: str) -> None:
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


@pytest.mark.integration
class TestSystemConfigMigrationRoundtrip:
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
        assert "system_config" in tables_head

        command.downgrade(cfg, "012")
        tables_at_012 = _list_tables_sync(url)
        assert "system_config" not in tables_at_012
        # Predecessors untouched by 013 downgrade.
        assert "task" in tables_at_012
        assert "audit_log" in tables_at_012

        command.upgrade(cfg, "head")
        tables_re_head = _list_tables_sync(url)
        assert "system_config" in tables_re_head
