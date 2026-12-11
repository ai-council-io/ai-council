"""Migration 070 on a real PostgreSQL: a purge is tracked on the project, archives and the sweep
report have tables, and the database refuses the rows no reader could make sense of (ADR-180).

Pinned: the constraints bite (a purge of an unknown kind, a purge with no moment, an archive with
no reason, a second sweep row), existing projects come through untouched with no purge set (the
control: a migration that marked every project would pass a test that looked only for columns),
and the downgrade removes what the upgrade added.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "services" / "state-service" / "src" / "state_service" / "migrations"
)


def _url(container: PostgresContainer) -> str:
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
        f"/{container.dbname}"
    )


def _run(url: str, body: Any) -> Any:  # noqa: ANN401 — whatever the scenario returns
    # A fresh engine per asyncio.run: alembic runs its own loop in between, and an asyncpg
    # connection must never outlive the loop that opened it.
    async def run() -> Any:  # noqa: ANN401
        engine = create_async_engine(url, echo=False)
        try:
            return await body(engine)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _execute(url: str, sql: str, **params: Any) -> list[Any]:  # noqa: ANN401
    async def body(engine: Any) -> list[Any]:  # noqa: ANN401
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params)
            return list(result) if result.returns_rows else []

    return _run(url, body)


def _refused(url: str, sql: str, **params: Any) -> bool:  # noqa: ANN401
    try:
        _execute(url, sql, **params)
    except IntegrityError:
        return True
    return False


def test_070_tracks_a_purge_and_refuses_what_no_reader_could_use(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    async def reset(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    _run(url, reset)
    try:
        command.upgrade(cfg, "069")
        owner = str(uuid.uuid4())
        project = str(uuid.uuid4())
        _execute(
            url,
            "INSERT INTO users (id, email, name, password_hash, role) "
            "VALUES (:id, :email, 'Owner', 'x', 'admin')",
            id=owner, email=f"{owner}@test.local",
        )
        _execute(
            url,
            "INSERT INTO projects (id, name, owner_id, languages) VALUES (:id, 'kept', :o, '[]')",
            id=project, o=owner,
        )

        command.upgrade(cfg, "070")

        # The control: the project that existed carries no purge, and was never cleared.
        assert _execute(
            url,
            "SELECT purge_kind, purge_requested_at, purge_error, last_clear FROM projects "
            "WHERE id = :id",
            id=project,
        ) == [(None, None, None, None)]
        assert _refused(url, "UPDATE projects SET purge_kind = 'erase', purge_requested_at = now()")
        assert _refused(url, "UPDATE projects SET purge_kind = 'delete'")  # no moment
        _execute(url, "UPDATE projects SET purge_kind = 'clear', purge_requested_at = now()")

        assert _refused(
            url,
            "INSERT INTO project_archives (id, project_id, reason, bundle) "
            "VALUES (:id, :p, 'whim', 'x')",
            id=str(uuid.uuid4()), p=project,
        )
        _execute(
            url,
            "INSERT INTO project_archives (id, project_id, reason, bundle, bundle_bytes) "
            "VALUES (:id, :p, 'delete', 'x', 1)",
            id=str(uuid.uuid4()), p=project,
        )

        _execute(url, "INSERT INTO orphan_sweep (id, swept_at) VALUES (1, now())")
        assert _refused(url, "INSERT INTO orphan_sweep (id, swept_at) VALUES (2, now())")

        command.downgrade(cfg, "069")
        columns = {row[0] for row in _execute(
            url,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'projects'",
        )}
        assert not {c for c in columns if c.startswith("purge_") or c == "last_clear"}
        tables = {row[0] for row in _execute(
            url, "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
        )}
        assert not {"project_archives", "orphan_sweep"} & tables
        assert _execute(url, "SELECT name FROM projects WHERE id = :id", id=project) == [("kept",)]
    finally:
        _run(url, reset)
