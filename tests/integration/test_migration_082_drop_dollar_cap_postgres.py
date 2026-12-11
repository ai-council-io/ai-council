"""Migration 082 on a real PostgreSQL: the dollar cap leaves every task's config, nothing else does.

A task's budget is caps per kind of token (``backend_config.token_caps``, owner decision 2026-10-28);
the product keeps no prices, so ``budget_usd_cap`` is read by nobody and has nothing to be translated
into. Left in place it reads as a limit the task does not have. Pinned here:

* the key goes from every task that carries it, alone or beside other settings;
* every other key of that config stays as it was, ``token_caps`` included (the control: a migration
  that emptied the config would pass a test that only looked for the dollar cap);
* a task without the key keeps its config as it was;
* the downgrade puts nothing back: a value nothing reads has no state to restore.
"""

from __future__ import annotations

import asyncio
import json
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

_WITH_SETTINGS = {
    "provider": "claude-code",
    "model": "opus",
    "budget_usd_cap": 5.0,
    "token_caps": {"output_tokens": 200_000},
}
_CAP_ALONE = {"budget_usd_cap": 2}
_WITHOUT = {"provider": "codex", "model": "gpt-5"}
_TASKS = {
    "with-settings": _WITH_SETTINGS,
    "cap-alone": _CAP_ALONE,
    "without": _WITHOUT,
}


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


def _seed(url: str) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        user_id, project_id = str(uuid.uuid4()), str(uuid.uuid4())
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO users (id, email, name) VALUES (:id, :email, 'Owner')"),
                {"id": user_id, "email": f"{user_id}@example.test"},
            )
            await conn.execute(
                text("INSERT INTO projects (id, name, owner_id) VALUES (:id, 'p', :owner)"),
                {"id": project_id, "owner": user_id},
            )
            for branch, config in _TASKS.items():
                await conn.execute(
                    text(
                        "INSERT INTO task (id, user_id, project_id, branch, backend_config, updated_at)"
                        " VALUES (:id, :user, :project, :branch, CAST(:config AS jsonb),"
                        " TIMESTAMPTZ '2026-10-01 12:00:00+00')",
                    ),
                    {
                        "id": str(uuid.uuid4()), "user": user_id, "project": project_id,
                        "branch": branch, "config": json.dumps(config),
                    },
                )

    _run(url, body)


def _configs(url: str) -> dict[str, tuple[dict[str, Any], str]]:
    async def body(engine: Any) -> dict[str, tuple[dict[str, Any], str]]:  # noqa: ANN401
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT branch, backend_config, updated_at FROM task"))
            return {row[0]: (row[1], row[2].isoformat()) for row in rows}

    return _run(url, body)


def test_082_removes_the_dollar_cap_and_keeps_every_other_setting(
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
        command.upgrade(cfg, "081")
        _seed(url)
        before = _configs(url)
        assert {branch: config for branch, (config, _) in before.items()} == _TASKS

        command.upgrade(cfg, "head")
        after = _configs(url)
        assert after["with-settings"][0] == {
            "provider": "claude-code", "model": "opus", "token_caps": {"output_tokens": 200_000},
        }
        assert after["cap-alone"][0] == {}
        assert after["without"] == before["without"], "a task without the key must not be rewritten"

        command.downgrade(cfg, "081")
        assert _configs(url) == after
    finally:
        _run(url, reset)
