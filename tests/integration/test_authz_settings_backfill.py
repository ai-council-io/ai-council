"""Migration 0008 — backfill ``project_feature:settings:view`` (ADR-041).

Gating ``/projects/:id/settings`` on a new project_feature takes the page away
from everyone whose role predates it. The migration restores exactly the prior
reachability: a role that could SEE a project (≥1 project_feature allow on it)
gets ``settings:view`` at that same scope — and nothing else.

These tests run the migration's real SQL against a real PostgreSQL, because the
whole statement IS the logic; a mock would test nothing.
"""

from __future__ import annotations

import asyncio
import pathlib
import re
from collections.abc import Generator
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
    / "0008_backfill_settings_view.py"
)

COMPANY = "11111111-1111-1111-1111-111111111111"
PROJECT = "33333333-3333-3333-3333-333333333333"


def _migration_sql(func: str) -> str:
    """Extract the raw statement from ``upgrade`` / ``downgrade``.

    Reading it out of the migration file (rather than restating it here) keeps
    the test honest: edit the migration and this exercises the edit.
    """
    source = MIGRATION.read_text(encoding="utf-8")
    body = source.split(f"def {func}() -> None:", 1)[1]
    match = re.search(r'"""(.*?)"""', body, re.DOTALL)
    assert match, f"no SQL literal found in {func}()"
    return match.group(1)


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
    """Roles FK to companies; create the tenant once per test database."""
    await session.execute(
        sa.text(
            "INSERT INTO companies (id, name, status) "
            "VALUES (CAST(:id AS uuid), 'Acme', 'active') ON CONFLICT DO NOTHING",
        ).bindparams(id=COMPANY),
    )


async def _role(session: Any, name: str, *, project_id: str = "") -> str:
    role_id = str(uuid4())
    await session.execute(
        sa.text(
            "INSERT INTO roles (id, company_id, project_id, name, is_system) "
            "VALUES (CAST(:id AS uuid), CAST(:co AS uuid), :pid, :name, false)",
        ).bindparams(id=role_id, co=COMPANY, pid=project_id, name=name),
    )
    return role_id


async def _grant(
    session: Any,
    role_id: str,
    *,
    resource_type: str = "project_feature",
    scope_id: str,
    feature: str,
    action: str,
    effect: int = 1,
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


async def _settings_rows(session: Any, role_id: str) -> list[tuple[str, str, int]]:
    rows = await session.execute(
        sa.text(
            "SELECT scope_id, action, effect FROM permissions "
            "WHERE role_id = CAST(:role AS uuid) AND resource_type = 'project_feature' "
            "AND feature = 'settings' ORDER BY scope_id, action",
        ).bindparams(role=role_id),
    )
    return [tuple(r) for r in rows.all()]


@pytest.mark.integration
class TestSettingsViewBackfill:
    def test_backfill(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            upgrade_sql = sa.text(_migration_sql("upgrade")).bindparams(
                rt="project_feature", feature="settings",
            )
            async with sessions() as session:
                await _company(session)
                # A role that could see one project → gains view at that scope.
                scoped = await _role(session, "Reviewer")
                await _grant(session, scoped, scope_id=PROJECT, feature="code", action="view")

                # A wildcard role → gains view at '*', not at a project id.
                wildcard = await _role(session, "Everything")
                await _grant(session, wildcard, scope_id="*", feature="knowledge", action="view")

                # Deny-only: the project was never visible, nothing to restore.
                denied = await _role(session, "Blocked")
                await _grant(
                    session, denied, scope_id=PROJECT, feature="code",
                    action="view", effect=0,
                )

                # An explicit decision about settings is never overwritten.
                explicit = await _role(session, "Explicitly denied settings")
                await _grant(session, explicit, scope_id=PROJECT, feature="code", action="view")
                await _grant(
                    session, explicit, scope_id=PROJECT, feature="settings",
                    action="view", effect=0,
                )

                # A non-project grant must not mint a project-scoped row.
                settings_only = await _role(session, "Ops")
                await _grant(
                    session, settings_only, resource_type="settings", scope_id="",
                    feature="vms", action="view",
                )

                await session.commit()

                await session.execute(upgrade_sql)
                await session.commit()

                assert await _settings_rows(session, scoped) == [(PROJECT, "view", 1)]
                assert await _settings_rows(session, wildcard) == [("*", "view", 1)]
                assert await _settings_rows(session, denied) == []
                # Untouched: still the human's deny, no allow added beside it.
                assert await _settings_rows(session, explicit) == [(PROJECT, "view", 0)]
                assert await _settings_rows(session, settings_only) == []

                # Idempotent: a second run inserts nothing (the unique
                # constraint would otherwise raise, which is itself the proof).
                await session.execute(upgrade_sql)
                await session.commit()
                assert await _settings_rows(session, scoped) == [(PROJECT, "view", 1)]

                # Downgrade removes what upgrade added and leaves the deny.
                await session.execute(
                    sa.text(_migration_sql("downgrade")).bindparams(
                        rt="project_feature", feature="settings",
                    ),
                )
                await session.commit()
                assert await _settings_rows(session, scoped) == []
                assert await _settings_rows(session, explicit) == [(PROJECT, "view", 0)]

        event_loop.run_until_complete(go())

    def test_edit_is_never_granted(
        self,
        sessions: async_sessionmaker[Any],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Restoring reachability must not hand out the right to CHANGE config."""

        async def go() -> None:
            async with sessions() as session:
                await _company(session)
                role = await _role(session, "Reader")
                await _grant(session, role, scope_id=PROJECT, feature="code", action="edit")
                await session.commit()

                await session.execute(
                    sa.text(_migration_sql("upgrade")).bindparams(
                        rt="project_feature", feature="settings",
                    ),
                )
                await session.commit()

                rows = await _settings_rows(session, role)
                assert rows == [(PROJECT, "view", 1)]
                assert all(action != "edit" for _scope, action, _effect in rows)

        event_loop.run_until_complete(go())
