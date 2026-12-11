"""Integration tests for the ``task`` table (T4.1, ADR-025).

Mirrors the shape of ``test_forge_tables.py`` — two coverage layers:

1. Model-level round-trip via ``Base.metadata.create_all``: happy path,
   CHECK constraint rejects bad status, FK cascade behaviour, VM-delete
   falls back to ``SET NULL``, server defaults stamp ``status='created'``
   and ``backend_config={}`` when the Python side omits them.
2. Alembic migration roundtrip (``upgrade head → downgrade 010 → upgrade
   head``) against a real Postgres testcontainer to confirm migration 011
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from state_service.models import (
    Base,
    DeveloperVM,
    Project,
    Repository,
    Task,
    User,
)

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


async def _seed_user_project_vm(
    session: Any,
    user_id: str,
    project_id: str,
    vm_id: str,
) -> None:
    # Flush users first so the FKs on Project.owner_id (nullable here) and
    # DeveloperVM.user_id (required) resolve cleanly — SQLAlchemy's unit of
    # work doesn't guarantee insertion order across unrelated tables.
    session.add(
        User(
            id=user_id,
            email=f"task-{user_id[:8]}@example.test",
            name="Task user",
            password_hash="x",
            role="user",
        ),
    )
    await session.flush()
    session.add(
        Project(
            id=project_id,
            name="task-proj",
            owner_id=user_id,
        ),
    )
    session.add(
        DeveloperVM(
            id=vm_id,
            user_id=user_id,
            name="dev-laptop",
        ),
    )
    await session.flush()


@pytest.mark.integration
class TestTaskTableModel:
    def test_roundtrip_insert_select(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="feat/workspace-p4",
                        base_commit="a" * 40,
                        stand_path=f"/var/lib/council-agent/dev/task-{task_id}",
                        status="active",
                        backend_config={"provider": "claude-code", "model": "sonnet"},
                    ),
                )
                await session.commit()

            async with session_factory() as session:
                row = (
                    await session.execute(
                        select(Task).where(Task.id == task_id),
                    )
                ).scalar_one()
                assert row.user_id == user_id
                assert row.project_id == project_id
                assert row.vm_id == vm_id
                assert row.branch == "feat/workspace-p4"
                assert row.base_commit == "a" * 40
                assert row.stand_path == f"/var/lib/council-agent/dev/task-{task_id}"
                assert row.status == "active"
                assert row.backend_config == {
                    "provider": "claude-code",
                    "model": "sonnet",
                }
                assert row.created_at is not None
                assert row.updated_at is not None

        event_loop.run_until_complete(run())

    def test_server_defaults_fill_status_and_backend_config(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                # Omit status + backend_config: server defaults should fire.
                row = Task(
                    id=task_id,
                    user_id=user_id,
                    project_id=project_id,
                    vm_id=vm_id,
                    branch="main",
                )
                session.add(row)
                await session.commit()
                await session.refresh(row)
                assert row.status == "created"
                assert row.backend_config == {}

        event_loop.run_until_complete(run())

    def test_status_check_rejects_unknown(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="main",
                        status="bogus",
                    ),
                )
                with pytest.raises(IntegrityError):
                    await session.commit()

        event_loop.run_until_complete(run())

    def test_vm_delete_sets_vm_id_null(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="main",
                    ),
                )
                await session.commit()

            # Hard-delete the VM row. Normally revoke instead — this is the
            # defensive path exercised by the ``ON DELETE SET NULL``.
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM developer_vm WHERE id = :vm"),
                    {"vm": vm_id},
                )

            async with session_factory() as session:
                row = (
                    await session.execute(
                        select(Task).where(Task.id == task_id),
                    )
                ).scalar_one()
                assert row.vm_id is None
                # Task itself survives.
                assert row.branch == "main"

        event_loop.run_until_complete(run())

    def test_project_delete_cascades_task(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="main",
                    ),
                )
                await session.commit()

            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM projects WHERE id = :pid"),
                    {"pid": project_id},
                )

            async with session_factory() as session:
                left = (
                    await session.execute(
                        select(Task).where(Task.id == task_id),
                    )
                ).all()
                assert left == []

        event_loop.run_until_complete(run())

    def test_user_delete_cascades_task(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="main",
                    ),
                )
                await session.commit()

            async with engine.begin() as conn:
                # projects.owner_id FK is NO ACTION by design — detach the
                # project before deleting its owner so only the task CASCADE
                # is exercised.
                await conn.execute(
                    text("DELETE FROM projects WHERE id = :pid"),
                    {"pid": project_id},
                )
                await conn.execute(
                    text("DELETE FROM users WHERE id = :uid"),
                    {"uid": user_id},
                )

            async with session_factory() as session:
                left = (
                    await session.execute(
                        select(Task).where(Task.id == task_id),
                    )
                ).all()
                assert left == []

        event_loop.run_until_complete(run())

    def test_all_canonical_statuses_accepted(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        statuses = (
            "created",
            "analyzing",
            "active",
            "submitted",
            "completed",
            "abandoned",
            "archived",
            "deleted",
        )

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                for s in statuses:
                    session.add(
                        Task(
                            id=str(uuid4()),
                            user_id=user_id,
                            project_id=project_id,
                            vm_id=vm_id,
                            branch=f"wip/{s}",
                            status=s,
                        ),
                    )
                await session.commit()

            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(Task).where(Task.user_id == user_id),
                    )
                ).scalars().all()
                assert sorted(r.status for r in rows) == sorted(statuses)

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


@pytest.mark.integration
class TestTaskMigrationRoundtrip:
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
        assert "task" in tables_head
        # Predecessor tables (010) remain.
        assert "developer_vm" in tables_head
        assert "vm_agent_token" in tables_head

        command.downgrade(cfg, "010")
        tables_at_010 = _list_tables_sync(url)
        assert "task" not in tables_at_010
        # Predecessors untouched by 011 downgrade.
        assert "developer_vm" in tables_at_010
        assert "vm_agent_token" in tables_at_010

        command.upgrade(cfg, "head")
        tables_re_head = _list_tables_sync(url)
        assert "task" in tables_re_head


def _list_columns_sync(url: str, table: str) -> set[str]:
    async def run() -> set[str]:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema='public' AND table_name=:t",
                        ),
                        {"t": table},
                    )
                ).scalars().all()
            return set(rows)
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.mark.integration
class TestTaskMRColumns:
    """Round-trip + CHECK coverage for the MR columns added in migration 012."""

    def test_mr_columns_roundtrip(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        from datetime import UTC, datetime

        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())
        polled_at = datetime(2026, 4, 24, 12, 30, 0, tzinfo=UTC)

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="feature/x",
                        status="submitted",
                        mr_provider_id="42",
                        mr_state="open",
                        mr_web_url=(
                            "https://gitlab.com/acme/x/-/merge_requests/42"
                        ),
                        mr_target_branch="main",
                        mr_last_polled_at=polled_at,
                    ),
                )
                await session.commit()

            async with session_factory() as session:
                row = (
                    await session.execute(
                        select(Task).where(Task.id == task_id),
                    )
                ).scalar_one()
                assert row.mr_provider_id == "42"
                assert row.mr_state == "open"
                assert (
                    row.mr_web_url
                    == "https://gitlab.com/acme/x/-/merge_requests/42"
                )
                assert row.mr_target_branch == "main"
                assert row.mr_last_polled_at == polled_at

        event_loop.run_until_complete(run())

    def test_mr_columns_default_to_null(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Pre-submission task — the MR columns are NULL until P8.5 fires
        # SetTaskMR after a successful create_mr.
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="main",
                    ),
                )
                await session.commit()

            async with session_factory() as session:
                row = (
                    await session.execute(
                        select(Task).where(Task.id == task_id),
                    )
                ).scalar_one()
                assert row.mr_provider_id is None
                assert row.mr_state is None
                assert row.mr_web_url is None
                assert row.mr_target_branch is None
                assert row.mr_last_polled_at is None

        event_loop.run_until_complete(run())

    def test_mr_state_check_rejects_unknown(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Mirrors the ck_task_status check above — the CHECK constraint is
        # the last line of defence against junk being written by a future
        # caller that bypasses the servicer's vocab validation.
        _, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        project_id = str(uuid4())
        vm_id = str(uuid4())
        task_id = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                await _seed_user_project_vm(session, user_id, project_id, vm_id)
                session.add(
                    Task(
                        id=task_id,
                        user_id=user_id,
                        project_id=project_id,
                        vm_id=vm_id,
                        branch="main",
                        mr_state="bogus",
                    ),
                )
                with pytest.raises(IntegrityError):
                    await session.commit()

        event_loop.run_until_complete(run())


@pytest.mark.integration
class TestTaskMRMigrationRoundtrip:
    def test_upgrade_adds_columns_downgrade_removes_them(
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
        cols_head = _list_columns_sync(url, "task")
        assert {
            "mr_provider_id",
            "mr_state",
            "mr_web_url",
            "mr_target_branch",
            "mr_last_polled_at",
        }.issubset(cols_head)

        command.downgrade(cfg, "011")
        cols_at_011 = _list_columns_sync(url, "task")
        assert "mr_provider_id" not in cols_at_011
        assert "mr_state" not in cols_at_011
        assert "mr_web_url" not in cols_at_011
        assert "mr_target_branch" not in cols_at_011
        assert "mr_last_polled_at" not in cols_at_011
        # Predecessor columns from migration 011 untouched.
        assert "branch" in cols_at_011
        assert "status" in cols_at_011

        command.upgrade(cfg, "head")
        cols_re_head = _list_columns_sync(url, "task")
        assert {
            "mr_provider_id",
            "mr_state",
            "mr_web_url",
            "mr_target_branch",
            "mr_last_polled_at",
        }.issubset(cols_re_head)


@pytest.mark.integration
class TestListTasksForPollJoin:
    """Integration coverage for ``StateRepository.list_tasks_for_poll`` — the
    join is server-side so local behaviour can only be validated against
    real Postgres.
    """

    def test_filters_by_status_mr_and_provider(
        self,
        fresh_db: tuple[str, AsyncEngine, async_sessionmaker[Any]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        from state_service.repository import StateRepository

        _url, _engine, session_factory = fresh_db
        user_id = str(uuid4())
        local_project_id = str(uuid4())
        github_project_id = str(uuid4())
        vm_id = str(uuid4())
        task_submitted_forge = str(uuid4())
        task_submitted_local = str(uuid4())
        task_submitted_no_mr = str(uuid4())
        task_active = str(uuid4())

        async def run() -> None:
            async with session_factory() as session:
                session.add(
                    User(
                        id=user_id,
                        email=f"poll-{user_id[:8]}@example.test",
                        name="Poll user",
                        password_hash="x",
                        role="user",
                    ),
                )
                await session.flush()
                session.add_all(
                    [
                        # Legacy local project — never eligible.
                        Project(
                            id=local_project_id,
                            name="local",
                            owner_id=user_id,
                        ),
                        Repository(
                            id=str(uuid4()),
                            project_id=local_project_id,
                            name="local-repo",
                            provider="local",
                            canonical_url=f"local://{local_project_id}",
                        ),
                        # Forge project — eligible host for polling.
                        Project(
                            id=github_project_id,
                            name="forge",
                            owner_id=user_id,
                        ),
                        Repository(
                            id=str(uuid4()),
                            project_id=github_project_id,
                            name="forge-repo",
                            provider="github",
                            canonical_url=(
                                f"https://github.com/acme/{github_project_id[:6]}"
                            ),
                            provider_repo_id="acme/alpha",
                        ),
                        DeveloperVM(
                            id=vm_id,
                            user_id=user_id,
                            name="dev",
                        ),
                    ],
                )
                await session.flush()
                session.add_all(
                    [
                        # Submitted + forge + mr_provider_id — eligible.
                        Task(
                            id=task_submitted_forge,
                            user_id=user_id,
                            project_id=github_project_id,
                            vm_id=vm_id,
                            branch="feat/a",
                            status="submitted",
                            mr_provider_id="101",
                            mr_state="open",
                        ),
                        # Submitted + local — filtered out by provider gate.
                        Task(
                            id=task_submitted_local,
                            user_id=user_id,
                            project_id=local_project_id,
                            vm_id=vm_id,
                            branch="feat/b",
                            status="submitted",
                            mr_provider_id="202",
                            mr_state="open",
                        ),
                        # Submitted + forge but no mr_provider_id — filtered
                        # out (defensive NULL gate).
                        Task(
                            id=task_submitted_no_mr,
                            user_id=user_id,
                            project_id=github_project_id,
                            vm_id=vm_id,
                            branch="feat/c",
                            status="submitted",
                        ),
                        # Active status — filtered out by status filter.
                        Task(
                            id=task_active,
                            user_id=user_id,
                            project_id=github_project_id,
                            vm_id=vm_id,
                            branch="feat/d",
                            status="active",
                            mr_provider_id="303",
                            mr_state="open",
                        ),
                    ],
                )
                await session.commit()

            repo = StateRepository(session_factory)
            rows = await repo.list_tasks_for_poll(status_filter=("submitted",))
            assert [t.id for t, _ in rows] == [task_submitted_forge]
            # Project tuple element carries the repositories (M8.1.b) —
            # the forge identity derives from the first forge repo.
            _, project = rows[0]
            repos = project.__dict__.get("repositories") or []
            assert any(
                r.provider == "github" and r.provider_repo_id == "acme/alpha"
                for r in repos
            )

        event_loop.run_until_complete(run())
