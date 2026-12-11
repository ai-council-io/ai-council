"""Migration 0009 — ``project_feature:c4`` becomes ``graph``; the retired pages lose their grants.

ADR-114 removed the C4, Dependencies and Expert Review pages. The grant called ``c4`` always
governed more than C4 — the entity graph, the branch list, the agent's dependency graph — so it
is renamed, not dropped, and a role keeps exactly the access it had. ``dependencies`` and
``expert_review`` gate nothing any more, so their rows go.

What this does NOT check: that a renamed grant is honoured by the gateway afterwards (that is
``require_project_permission("graph", …)``, covered by the gateway's route tests), or anything
about roles on a live install (the migration's docstring carries that measurement and its probe).

The statements run against a real PostgreSQL, because the statements ARE the logic, and they
are taken from the migration module itself rather than restated here: edit the migration and
this exercises the edit.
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
    / "0009_graph_feature_replaces_c4.py"
)

COMPANY = "11111111-1111-1111-1111-111111111111"
PROJECT = "33333333-3333-3333-3333-333333333333"


def _migration() -> ModuleType:
    """Load the migration file as a module — its statements are what gets tested."""
    spec = importlib.util.spec_from_file_location("authz_migration_0009", MIGRATION)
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


async def _role(session: Any, name: str) -> str:
    role_id = str(uuid4())
    await session.execute(
        sa.text(
            "INSERT INTO roles (id, company_id, project_id, name, is_system) "
            "VALUES (CAST(:id AS uuid), CAST(:co AS uuid), '', :name, false)",
        ).bindparams(id=role_id, co=COMPANY, name=name),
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


async def _rows(session: Any, role_id: str) -> list[tuple[str, str, str, str, int]]:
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


@pytest.mark.integration
class TestGraphFeatureReplacesC4:
    def test_every_c4_grant_becomes_the_same_graph_grant(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Scope, action and effect travel unchanged — a deny stays a deny."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Architect")
                await _grant(session, role, feature="c4", action="view")
                await _grant(session, role, feature="c4", action="edit", scope_id=PROJECT, effect=0)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", "*", "graph", "view", 1),
                    ("project_feature", PROJECT, "graph", "edit", 0),
                ]

        event_loop.run_until_complete(go())

    def test_an_existing_graph_row_keeps_the_stricter_effect(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Two rows for one (role, scope, action) cannot both survive the rename — the unique
        constraint forbids it. Merging must not WIDEN access, so a deny on either side wins,
        whichever side carried it; allow + allow stays allow (control)."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Mixed")
                # deny on the old side
                await _grant(session, role, feature="c4", action="view", effect=0)
                await _grant(session, role, feature="graph", action="view", effect=1)
                # deny on the new side
                await _grant(session, role, feature="c4", action="edit", effect=1)
                await _grant(session, role, feature="graph", action="edit", effect=0)
                # allow on both — the control: nothing to tighten
                await _grant(session, role, feature="c4", action="view", scope_id=PROJECT)
                await _grant(session, role, feature="graph", action="view", scope_id=PROJECT)
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", "*", "graph", "edit", 0),
                    ("project_feature", "*", "graph", "view", 0),
                    ("project_feature", PROJECT, "graph", "view", 1),
                ]

        event_loop.run_until_complete(go())

    def test_the_retired_features_lose_their_grants_and_nothing_else_moves(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Full")
                for feature in ("dependencies", "expert_review"):
                    await _grant(session, role, feature=feature, action="view")
                    await _grant(session, role, feature=feature, action="edit", effect=0)
                # Positive controls: a sibling project feature and a settings grant survive.
                await _grant(session, role, feature="code", action="view")
                await _grant(
                    session, role, resource_type="settings", scope_id="",
                    feature="vms", action="view",
                )
                await session.commit()

                await _run(session, migration.upgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", "*", "code", "view", 1),
                    ("settings", "", "vms", "view", 1),
                ]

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
                await _grant(session, role, feature="c4", action="view")
                await _grant(session, role, feature="expert_review", action="view")
                await session.commit()

                await _run(session, migration.upgrade_statements())
                first = await _rows(session, role)
                await _run(session, migration.upgrade_statements())

                assert first == [("project_feature", "*", "graph", "view", 1)]
                assert await _rows(session, role) == first

        event_loop.run_until_complete(go())

    def test_downgrade_restores_the_name_but_not_the_retired_grants(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """What the downgrade can and cannot give back, as its docstring states it."""
        migration = _migration()

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "RoundTrip")
                await _grant(session, role, feature="c4", action="view", effect=0)
                await _grant(session, role, feature="dependencies", action="view")
                await session.commit()

                await _run(session, migration.upgrade_statements())
                await _run(session, migration.downgrade_statements())

                assert await _rows(session, role) == [
                    ("project_feature", "*", "c4", "view", 0),
                ]

        event_loop.run_until_complete(go())
