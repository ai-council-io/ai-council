"""Migration 069 on a real PostgreSQL: the stored GitHub App slug is removed, nothing else is.

GitHub names an App's slug and page itself (``GET /app``), so ``forge.github.app_slug`` is read by
nobody any more. The row is not harmless to keep: the key was classified non-secret, so its value
was shown on Settings → Git Forges in clear — and on 2026-09-28 the value an admin had put there was
the App's client secret, because GitHub's App page shows no field called "slug". Pinned here:

* the slug row goes, while the App ID and the private key — the App itself — stay (the control:
  a migration that emptied the table would pass a test that only looked for the slug);
* the downgrade leaves the table as it is: a value nothing reads is not put back.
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
_APP_KEYS = (
    "forge.github.app_id",
    "forge.github.app_slug",
    "forge.github.app_private_key_pem",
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


def _keys(url: str) -> set[str]:
    async def body(engine: Any) -> set[str]:  # noqa: ANN401
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT key FROM system_config"))
            return {row[0] for row in rows}

    return _run(url, body)


def test_069_removes_the_slug_and_keeps_the_app(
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
        command.upgrade(cfg, "068")

        async def seed(engine: Any) -> None:  # noqa: ANN401
            async with engine.begin() as conn:
                for key in _APP_KEYS:
                    await conn.execute(
                        text("INSERT INTO system_config (key, value_enc) VALUES (:k, :v)"),
                        {"k": key, "v": uuid.uuid4().bytes},
                    )

        _run(url, seed)
        assert _keys(url) == set(_APP_KEYS)

        command.upgrade(cfg, "head")
        assert _keys(url) == {"forge.github.app_id", "forge.github.app_private_key_pem"}

        command.downgrade(cfg, "068")
        assert _keys(url) == {"forge.github.app_id", "forge.github.app_private_key_pem"}
    finally:
        _run(url, reset)
