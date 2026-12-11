"""Migration 0010 — the grants that gated nothing either start gating something, or go.

ADR-120. Four `edit` cells are removed with their features made view-only, so their stored rows
are deleted (the startup backfill only ever adds, so nothing else would). Five grants start being
checked where nothing checked them before, and each is backfilled to exactly the people who could
already do the thing it now gates — so an upgrade takes nothing from anybody:

  chat:edit    <- chat:view                     writing in the AI Chat was open to its readers
  code:edit    <- any project_feature allow     creating a task needed only project visibility
  review:edit  <- settings:edit                 the merge-request watch sat under settings:edit
  settings:profile view+edit, settings:license:view
               <- every live global role        API keys and the license page were open to all

What this does NOT check: that the gateway honours the new keys afterwards (the route tests do),
or who on a live install ends up without a global role and so without the settings grants — the
migration's docstring carries that measurement and its probe.

The statements run against a real PostgreSQL, because the statements ARE the logic, and they are
taken from the migration module itself rather than restated here.
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
from collections.abc import Generator
from types import ModuleType
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from authz_service.models import Base
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

MIGRATION = (
    pathlib.Path(__file__).resolve().parents[2]
    / "services/authz-service/src/authz_service/migrations/versions"
    / "0010_idle_grants_wired.py"
)

COMPANY = "11111111-1111-1111-1111-111111111111"
PROJECT = "33333333-3333-3333-3333-333333333333"
OTHER_PROJECT = "44444444-4444-4444-4444-444444444444"

Row = tuple[str, str, str, str, int]


def _migration() -> ModuleType:
    """Load the migration file as a module — its statements are what gets tested."""
    spec = importlib.util.spec_from_file_location("authz_migration_0010", MIGRATION)
    assert spec is not None and spec.loader is not None, f"cannot load {MIGRATION}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def sessions(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[async_sessionmaker[Any], None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    factory = event_loop.run_until_complete(_setup())
    yield factory

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


async def _company(session: Any) -> None:
    await session.execute(
        sa.text(
            "INSERT INTO companies (id, name, status) "
            "VALUES (CAST(:id AS uuid), 'Acme', 'active') ON CONFLICT DO NOTHING",
        ).bindparams(id=COMPANY),
    )


async def _role(session: Any, name: str, *, project_id: str = "", deleted: bool = False) -> str:
    role_id = str(uuid4())
    await session.execute(
        sa.text(
            "INSERT INTO roles (id, company_id, project_id, name, is_system, deleted_at) "
            "VALUES (CAST(:id AS uuid), CAST(:co AS uuid), :project, :name, false, "
            "CASE WHEN :deleted THEN now() ELSE NULL END)",
        ).bindparams(id=role_id, co=COMPANY, project=project_id, name=name, deleted=deleted),
    )
    return role_id


async def _grant(
    session: Any,
    role_id: str,
    *,
    feature: str,
    action: str,
    scope_id: str = "*",
    effect: int = 1,
    resource_type: str = "project_feature",
) -> None:
    await session.execute(
        sa.text(
            "INSERT INTO permissions "
            "(id, role_id, resource_type, scope_id, feature, action, effect) "
            "VALUES (CAST(:id AS uuid), CAST(:role AS uuid), :rt, :scope, "
            ":feature, :action, :effect)",
        ).bindparams(
            id=str(uuid4()), role=role_id, rt=resource_type, scope=scope_id,
            feature=feature, action=action, effect=effect,
        ),
    )


async def _rows(session: Any, role_id: str) -> list[Row]:
    """Every grant of a role as ``(resource_type, scope, feature, action, effect)``."""
    rows = await session.execute(
        sa.text(
            "SELECT resource_type, scope_id, feature, action, effect FROM permissions "
            "WHERE role_id = CAST(:role AS uuid) "
            "ORDER BY resource_type, scope_id, feature, action",
        ).bindparams(role=role_id),
    )
    return [tuple(r) for r in rows.all()]


async def _run(session: Any, statements: list[Any]) -> None:
    for statement in statements:
        await session.execute(statement)
    await session.commit()


# What every live global role receives, whatever else it holds.
_SETTINGS_FOR_EVERY_GLOBAL_ROLE: list[Row] = [
    ("settings", "", "license", "view", 1),
    ("settings", "", "profile", "edit", 1),
    ("settings", "", "profile", "view", 1),
]


@pytest.mark.integration
class TestIdleGrantsWired:
    def test_the_removed_cells_lose_their_rows_and_their_siblings_stay(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Auditor", project_id=PROJECT)
                await _grant(session, role, feature="compliance", action="edit", scope_id=PROJECT)
                await _grant(session, role, feature="compliance", action="edit", effect=0)
                # Control: the view cell of the same feature is untouched.
                await _grant(session, role, feature="compliance", action="view", scope_id=PROJECT)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", PROJECT, "code", "edit", 1),
                    ("project_feature", PROJECT, "compliance", "view", 1),
                ]

        event_loop.run_until_complete(go())

    def test_the_installation_wide_edits_go_and_a_settings_sibling_stays(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Ops")
                for feature in ("license", "backends", "analysis_sources"):
                    await _grant(
                        session, role, resource_type="settings", scope_id="",
                        feature=feature, action="edit",
                    )
                await _grant(
                    session, role, resource_type="settings", scope_id="",
                    feature="vms", action="edit",
                )
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    *_SETTINGS_FOR_EVERY_GLOBAL_ROLE,
                    ("settings", "", "vms", "edit", 1),
                ]

        event_loop.run_until_complete(go())

    def test_writing_in_the_chat_follows_reading_it(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Per scope, and only from an allow: a denied reader could not write before either."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Chatter", project_id=PROJECT)
                await _grant(session, role, feature="chat", action="view", scope_id=PROJECT)
                denied = await _role(session, "Muted", project_id=OTHER_PROJECT)
                await _grant(session, denied, feature="chat", action="view", scope_id=OTHER_PROJECT, effect=0)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", PROJECT, "chat", "edit", 1),
                    ("project_feature", PROJECT, "chat", "view", 1),
                    ("project_feature", PROJECT, "code", "edit", 1),
                ]
                assert await _rows(session, denied) == [
                    ("project_feature", OTHER_PROJECT, "chat", "view", 0),
                ]

        event_loop.run_until_complete(go())

    def test_starting_a_task_follows_seeing_the_project(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Any allow on a project was enough to start a task there, so any allow earns code:edit
        at that scope — and a role whose only rows are denies could not see the project at all."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                reader = await _role(session, "Reader", project_id=PROJECT)
                await _grant(session, reader, feature="knowledge", action="view", scope_id=PROJECT)
                blind = await _role(session, "Blind", project_id=OTHER_PROJECT)
                await _grant(session, blind, feature="knowledge", action="view", scope_id=OTHER_PROJECT, effect=0)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, reader) == [
                    ("project_feature", PROJECT, "code", "edit", 1),
                    ("project_feature", PROJECT, "knowledge", "view", 1),
                ]
                assert await _rows(session, blind) == [
                    ("project_feature", OTHER_PROJECT, "knowledge", "view", 0),
                ]

        event_loop.run_until_complete(go())

    def test_the_merge_request_watch_follows_whoever_could_configure_it(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Maintainer", project_id=PROJECT)
                await _grant(session, role, feature="settings", action="edit", scope_id=PROJECT)
                # Control: settings:view alone configured nothing, so it earns no review:edit.
                viewer = await _role(session, "Viewer", project_id=OTHER_PROJECT)
                await _grant(session, viewer, feature="settings", action="view", scope_id=OTHER_PROJECT)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", PROJECT, "code", "edit", 1),
                    ("project_feature", PROJECT, "review", "edit", 1),
                    ("project_feature", PROJECT, "settings", "edit", 1),
                ]
                assert await _rows(session, viewer) == [
                    ("project_feature", OTHER_PROJECT, "code", "edit", 1),
                    ("project_feature", OTHER_PROJECT, "settings", "view", 1),
                ]

        event_loop.run_until_complete(go())

    def test_an_existing_row_of_the_target_key_is_never_overwritten(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """An explicit deny set by a person stays a deny: a migration that widens access has
        made a security decision nobody took."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Careful")
                await _grant(session, role, feature="chat", action="view")
                await _grant(session, role, feature="chat", action="edit", effect=0)
                await _grant(session, role, feature="code", action="edit", effect=0)
                await _grant(session, role, feature="settings", action="edit")
                await _grant(session, role, feature="review", action="edit", effect=0)
                await _grant(
                    session, role, resource_type="settings", scope_id="",
                    feature="profile", action="edit", effect=0,
                )
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", "*", "chat", "edit", 0),
                    ("project_feature", "*", "chat", "view", 1),
                    ("project_feature", "*", "code", "edit", 0),
                    ("project_feature", "*", "review", "edit", 0),
                    ("project_feature", "*", "settings", "edit", 1),
                    ("settings", "", "license", "view", 1),
                    ("settings", "", "profile", "edit", 0),
                    ("settings", "", "profile", "view", 1),
                ]

        event_loop.run_until_complete(go())

    def test_the_settings_grants_reach_live_global_roles_only(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A project role carries no settings grants (the matrix offers none there), and a
        deleted role is nobody's."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                empty_global = await _role(session, "Newcomer")
                project_role = await _role(session, "Project", project_id=PROJECT)
                gone = await _role(session, "Gone", deleted=True)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, empty_global) == _SETTINGS_FOR_EVERY_GLOBAL_ROLE
                assert await _rows(session, project_role) == []
                assert await _rows(session, gone) == []

        event_loop.run_until_complete(go())

    def test_a_second_run_changes_nothing(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Twice")
                await _grant(session, role, feature="chat", action="view")
                await _grant(session, role, feature="settings", action="edit")
                await _grant(session, role, resource_type="settings", scope_id="", feature="license", action="edit")
                await session.commit()

                await _run(session, migration.upgrade_statements())
                first = await _rows(session, role)
                await _run(session, migration.upgrade_statements())

                assert first == [
                    ("project_feature", "*", "chat", "edit", 1),
                    ("project_feature", "*", "chat", "view", 1),
                    ("project_feature", "*", "code", "edit", 1),
                    ("project_feature", "*", "review", "edit", 1),
                    ("project_feature", "*", "settings", "edit", 1),
                    *_SETTINGS_FOR_EVERY_GLOBAL_ROLE,
                ]
                assert await _rows(session, role) == first

        event_loop.run_until_complete(go())
