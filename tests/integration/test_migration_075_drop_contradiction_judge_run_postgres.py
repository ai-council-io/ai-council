"""Migration 075 on a real PostgreSQL: the contradiction judge's journal goes, nothing else does.

The judge is removed with the curator (KC-2.21, R-KR-43); nothing writes or reads
``contradiction_judge_run`` any more. Pinned here:

* the table and its index are gone at head, while the table migration 074 created beside it stays
  (the control: a migration that dropped the wrong table, or every table, would pass a test that
  only looked for the judge's);
* the downgrade recreates the table with its index, empty — the rows are not recoverable, and the
  shape is what a downgrade can honestly give back.
"""

from __future__ import annotations

import asyncio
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
_JOURNAL = "contradiction_judge_run"
_JOURNAL_INDEX = "ix_contradiction_judge_run_project_started"
_NEIGHBOUR = "vector_reconcile"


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


def _present(url: str) -> tuple[set[str], set[str]]:
    """The public tables and indexes among the ones this test is about."""
    async def body(engine: Any) -> tuple[set[str], set[str]]:  # noqa: ANN401
        async with engine.connect() as conn:
            tables = await conn.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename = ANY(:names)",
            ), {"names": [_JOURNAL, _NEIGHBOUR]})
            indexes = await conn.execute(text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexname = :name",
            ), {"name": _JOURNAL_INDEX})
            return {row[0] for row in tables}, {row[0] for row in indexes}

    return _run(url, body)


def _journal_rows(url: str) -> int:
    async def body(engine: Any) -> int:  # noqa: ANN401
        async with engine.connect() as conn:
            return int((await conn.execute(text(f"SELECT count(*) FROM {_JOURNAL}"))).scalar_one())

    return _run(url, body)


def test_075_drops_the_judge_journal_and_keeps_its_neighbour(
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
        command.upgrade(cfg, "074")
        assert _present(url) == ({_JOURNAL, _NEIGHBOUR}, {_JOURNAL_INDEX})

        command.upgrade(cfg, "head")
        assert _present(url) == ({_NEIGHBOUR}, set())

        command.downgrade(cfg, "074")
        assert _present(url) == ({_JOURNAL, _NEIGHBOUR}, {_JOURNAL_INDEX})
        assert _journal_rows(url) == 0
    finally:
        _run(url, reset)
