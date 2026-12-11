"""Migration 087 on a real PostgreSQL: a computer row names the build that computed it (HK-7.50).

Every count on a machine's row — an agent's functions, a level's shortcomings — is the verdict of the
hook program installed there, so the row has to say which build produced it, and whether that build
is older than the checkout it is linked to. Pinned here:

* a row written by an install OLDER than the field reads empty texts and ``false`` — "unknown", not
  a claim that the program is current (the control: reading a default as "fine" would pass a test
  that only looked at a fresh row);
* a row written after the migration carries all three values through a round trip;
* the downgrade drops the columns and the upgrade runs again on the downgraded database.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "services" / "state-service" / "src" / "state_service" / "migrations"
)
_BUILD = {
    "built_at": "2026-12-10T20:27:00Z",
    "working_copy": "abc1234, with uncommitted changes",
    "program_stale": True,
}


def _url(container: PostgresContainer) -> str:
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
        f"/{container.dbname}"
    )


def _run(url: str, body: Any) -> Any:  # noqa: ANN401 — whatever the scenario returns
    async def run() -> Any:  # noqa: ANN401
        engine = create_async_engine(url, echo=False)
        try:
            return await body(engine)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _reset(url: str) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    _run(url, body)


def _seed_user_and_computer(url: str) -> tuple[str, str]:
    """A person and one computer of theirs, written before the new columns existed."""
    user_id, machine_id = str(uuid.uuid4()), str(uuid.uuid4())

    async def body(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO users (id, email, name) VALUES (:id, :email, 'Owner')"),
                {"id": user_id, "email": f"{user_id}@example.test"},
            )
            await conn.execute(
                text(
                    "INSERT INTO hook_machines"
                    " (user_id, machine_id, platform, os_name, program, council_version)"
                    " VALUES (:user, :machine, 'Linux x86_64', 'Ubuntu 24.04', 'linux-x86_64', '')",
                ),
                {"user": user_id, "machine": machine_id},
            )

    _run(url, body)
    return user_id, machine_id


def _computer(url: str, machine_id: str) -> dict[str, Any]:
    async def body(engine: Any) -> dict[str, Any]:  # noqa: ANN401
        async with engine.connect() as conn:
            row = (await conn.execute(
                text(
                    "SELECT built_at, working_copy, program_stale FROM hook_machines"
                    " WHERE machine_id = :machine",
                ),
                {"machine": machine_id},
            )).one()
            return {"built_at": row[0], "working_copy": row[1], "program_stale": row[2]}

    return _run(url, body)


def _write_build(url: str, machine_id: str, build: dict[str, Any]) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE hook_machines SET built_at = :built_at, working_copy = :working_copy,"
                    " program_stale = :program_stale WHERE machine_id = :machine",
                ),
                {**build, "machine": machine_id},
            )

    _run(url, body)


def _columns(url: str) -> set[str]:
    async def body(engine: Any) -> set[str]:  # noqa: ANN401
        async with engine.connect() as conn:
            rows = await conn.execute(text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'hook_machines'"
                " AND column_name IN ('built_at', 'working_copy', 'program_stale')",
            ))
            return {row[0] for row in rows}

    return _run(url, body)


def test_087_names_the_build_and_leaves_an_older_row_unknown(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    _reset(url)
    try:
        command.upgrade(cfg, "086")
        assert _columns(url) == set(), "control: 086 must not carry the columns yet"
        _, machine = _seed_user_and_computer(url)

        command.upgrade(cfg, "head")

        # A row written by an install older than the field says "unknown", not "current".
        assert _computer(url, machine) == {"built_at": "", "working_copy": "", "program_stale": False}
        # And a row written now carries what the program sent.
        _write_build(url, machine, _BUILD)
        assert _computer(url, machine) == _BUILD

        command.downgrade(cfg, "086")
        assert _columns(url) == set(), "the downgrade drops the three columns"
        command.upgrade(cfg, "head")
        assert _columns(url) == {"built_at", "working_copy", "program_stale"}, "and the upgrade runs again"
    finally:
        _reset(url)
