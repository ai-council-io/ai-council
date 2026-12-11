"""Migration 079 admits Bitbucket wherever a provider is checked, and its downgrade takes it out.

Real Postgres through Alembic: the four CHECKs a forge must pass (repository, credential, token,
OAuth nonce) name ``bitbucket`` at head; a Bitbucket connection can be stored; the downgrade to
078 removes it and narrows the CHECKs so the database refuses Bitbucket again; the upgrade
restores them. What the constraint text says and what the database does are both read — a
definition that names the provider and still refuses a row would pass the first check alone.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

if TYPE_CHECKING:
    from alembic.config import Config
    from testcontainers.community.postgres import PostgresContainer

_CONSTRAINTS = (
    "ck_repositories_provider",
    "ck_forge_credential_provider",
    "ck_user_oauth_token_provider",
    "ck_oauth_state_provider",
)


def _database_url(container: PostgresContainer) -> str:
    host = container.get_container_host_ip()
    port = container.get_exposed_port(5432)
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{host}:{port}/{container.dbname}"
    )


def _sql(url: str, statement: str, **params: object) -> list[tuple[object, ...]]:
    """One statement on a fresh engine — Alembic runs its own event loop between calls."""

    async def run() -> list[tuple[object, ...]]:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(statement), params)
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _definitions(url: str) -> dict[str, str]:
    rows = _sql(
        url,
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = ANY(:names)",
        names=list(_CONSTRAINTS),
    )
    return {str(name): str(definition) for name, definition in rows}


def _store_a_bitbucket_connection(url: str) -> str:
    user_id = str(uuid4())
    _sql(
        url,
        "INSERT INTO users (id, email, name, password_hash, role) VALUES (:id, :email, 'B', 'x', 'user')",
        id=user_id, email=f"bb-{user_id[:8]}@example.test",
    )
    _sql(
        url,
        "INSERT INTO forge_credential (user_id, provider, auth_method, base_url) "
        "VALUES (:id, 'bitbucket', 'personal_token', 'https://bb.example.test')",
        id=user_id,
    )
    _sql(
        url,
        "INSERT INTO user_oauth_token (user_id, provider, access_token_enc, expires_at, scopes) "
        "VALUES (:id, 'bitbucket', 'sealed', now() + interval '30 days', '{}')",
        id=user_id,
    )
    return user_id


def _bitbucket_rows(url: str) -> int:
    rows = _sql(
        url,
        "SELECT (SELECT count(*) FROM forge_credential WHERE provider = 'bitbucket') "
        "+ (SELECT count(*) FROM user_oauth_token WHERE provider = 'bitbucket')",
    )
    return int(rows[0][0])  # type: ignore[arg-type]


def _alembic(url: str, monkeypatch: pytest.MonkeyPatch) -> Config:
    from alembic.config import Config
    from state_service import config as state_config

    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[2] / "services/state-service/src/state_service/migrations"),
    )
    return cfg


@pytest.mark.integration
def test_bitbucket_is_admitted_at_head_and_taken_out_by_the_downgrade(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command

    url = _database_url(postgres_container)
    _sql(url, "DROP SCHEMA public CASCADE")
    _sql(url, "CREATE SCHEMA public")
    cfg = _alembic(url, monkeypatch)

    command.upgrade(cfg, "head")
    at_head = _definitions(url)
    assert set(at_head) == set(_CONSTRAINTS)
    assert all("'bitbucket'" in definition for definition in at_head.values()), at_head
    user_id = _store_a_bitbucket_connection(url)
    assert _bitbucket_rows(url) == 2  # noqa: PLR2004 — the credential row and its token

    command.downgrade(cfg, "078")
    assert _bitbucket_rows(url) == 0
    assert not any("'bitbucket'" in definition for definition in _definitions(url).values())
    with pytest.raises(IntegrityError, match="ck_forge_credential_provider"):
        _sql(
            url,
            "INSERT INTO forge_credential (user_id, provider, auth_method, base_url) "
            "VALUES (:id, 'bitbucket', 'personal_token', 'https://bb.example.test')",
            id=user_id,
        )

    command.upgrade(cfg, "head")
    assert all("'bitbucket'" in definition for definition in _definitions(url).values())
