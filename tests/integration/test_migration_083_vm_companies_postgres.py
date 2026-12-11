"""Migration 083 on a real PostgreSQL: the local agent already installed opens to the default company.

RN-D21: a machine is open to a set of companies. The installer's local agent starts open to the
default company; one registered before the column existed gets it from this migration, once.
Pinned here:

* a live ``council_host`` machine opens to the default company — the one
  ``AI_COUNCIL_DEFAULT_COMPANY_ID`` names, or the platform's fallback when it names none;
* a revoked ``council_host`` machine, a developer's VM, and a row from before placement existed
  stay open to nobody (the controls: a migration that opened every row would pass a test that
  only looked at the local agent);
* the downgrade drops the column, and the upgrade runs again on a downgraded database.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import state_service
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

# The migrations of the state_service that is imported, so the test reads what it runs against.
_MIGRATIONS = Path(state_service.__file__).resolve().parent / "migrations"

_FALLBACK_COMPANY = "00000000-0000-0000-0000-000000000001"
_NAMED_COMPANY = "5e5e5e5e-0000-4000-8000-00000000005e"

#: name -> (metadata, revoked)
_MACHINES: dict[str, tuple[dict[str, str], bool]] = {
    "local agent": ({"placement": "council_host"}, False),
    "revoked local agent": ({"placement": "council_host"}, True),
    "laptop": ({"placement": "vm"}, False),
    "before placement": ({}, False),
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


def _reset(url: str) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    _run(url, body)


def _seed(url: str) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        user_id = str(uuid.uuid4())
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO users (id, email, name) VALUES (:id, :email, 'Owner')"),
                {"id": user_id, "email": f"{user_id}@example.test"},
            )
            for name, (metadata, revoked) in _MACHINES.items():
                await conn.execute(
                    text(
                        "INSERT INTO developer_vm (id, user_id, name, enrollment_status, metadata,"
                        " revoked_at) VALUES (:id, :user, :name, :status, CAST(:metadata AS jsonb),"
                        " CASE WHEN :revoked THEN now() END)",
                    ),
                    {
                        "id": str(uuid.uuid4()), "user": user_id, "name": name,
                        "status": "revoked" if revoked else "online",
                        "metadata": json.dumps(metadata), "revoked": revoked,
                    },
                )

    _run(url, body)


def _open_to(url: str) -> dict[str, list[str]]:
    async def body(engine: Any) -> dict[str, list[str]]:  # noqa: ANN401
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT name, shared_company_ids FROM developer_vm"))
            return {row[0]: [str(company) for company in row[1]] for row in rows}

    return _run(url, body)


def _columns(url: str) -> set[str]:
    async def body(engine: Any) -> set[str]:  # noqa: ANN401
        async with engine.connect() as conn:
            rows = await conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'developer_vm'",
            ))
            return {row[0] for row in rows}

    return _run(url, body)


@pytest.mark.parametrize(
    ("named", "expected"),
    [(None, _FALLBACK_COMPANY), (_NAMED_COMPANY, _NAMED_COMPANY)],
    ids=["fallback-company", "named-company"],
)
def test_083_opens_the_installed_local_agent_to_the_default_company_and_nothing_else(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
    named: str | None, expected: str,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    if named is None:
        monkeypatch.delenv("AI_COUNCIL_DEFAULT_COMPANY_ID", raising=False)
    else:
        monkeypatch.setenv("AI_COUNCIL_DEFAULT_COMPANY_ID", named)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    _reset(url)
    try:
        command.upgrade(cfg, "082")
        _seed(url)

        command.upgrade(cfg, "head")
        assert _open_to(url) == {
            "local agent": [expected],
            "revoked local agent": [],
            "laptop": [],
            "before placement": [],
        }

        command.downgrade(cfg, "082")
        assert "shared_company_ids" not in _columns(url)
        command.upgrade(cfg, "head")
        assert _open_to(url)["local agent"] == [expected]
    finally:
        _reset(url)
