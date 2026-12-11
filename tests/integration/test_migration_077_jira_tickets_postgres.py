"""Migration 077 on a real PostgreSQL: Jira is a ticket provider, and a credential carries an account.

Jira Cloud signs in with the email of an Atlassian account AND an API token, so the credential
gained a second, non-secret part. Pinned here, on the schema ALEMBIC builds:

* before 077 the database refuses a ``jira`` credential (the control: the CHECK is live, so the
  acceptance after the upgrade is the migration's doing);
* a credential saved before 077 reads back with an EMPTY account — Redmine and GitHub sign in with
  the secret alone, which is exactly what those rows held;
* after 077 a Jira credential with its account goes through the servicer and comes back with it
  (a second save replaces the account with the token — the pair is never half old),
  and a provider nobody listed is still refused;
* the downgrade refuses while a Jira row exists, and drops the column and restores the CHECK once
  none does.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetTicketCredentialRequest,
    UpsertTicketCredentialRequest,
)
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.crypto import SystemConfigCipher
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "services" / "state-service" / "src" / "state_service" / "migrations"
)
_CIPHER = SystemConfigCipher([Fernet.generate_key()])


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


def _reset_public_schema(url: str) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    _run(url, body)


async def _insert_credential(engine: Any, user_id: str, provider: str) -> None:  # noqa: ANN401
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO ticket_credential (user_id, provider, api_key_enc, base_url) "
                "VALUES (:user, :provider, :key, 'https://x.example')",
            ),
            {"user": user_id, "provider": provider, "key": _CIPHER.encrypt("secret")},
        )


async def _refused(engine: Any, user_id: str, provider: str) -> bool:  # noqa: ANN401
    try:
        await _insert_credential(engine, user_id, provider)
    except IntegrityError:
        return True
    return False


def _has_account_column(url: str) -> int:
    async def body(engine: Any) -> int:  # noqa: ANN401
        async with engine.connect() as conn:
            return (await conn.execute(text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'ticket_credential' AND column_name = 'account'",
            ))).scalar_one()

    return _run(url, body)


def test_077_admits_jira_keeps_old_credentials_whole_and_undoes_itself(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    _reset_public_schema(url)
    try:
        # The users are made by today's code on today's schema, which is then taken back to 076:
        # made at 076 through the models, they would carry every column a later migration added.
        command.upgrade(cfg, "head")

        async def people(engine: Any) -> dict[str, str]:  # noqa: ANN401
            repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
            made: dict[str, str] = {}
            for who in ("legacy", "jira"):
                user: Any = await repo.create_user(
                    email=f"{who}-{uuid.uuid4()}@test.local", name=who, password_hash="x",
                )
                made[who] = user.id
            return made

        made = _run(url, people)
        command.downgrade(cfg, "076")

        async def before(engine: Any) -> bool:  # noqa: ANN401
            await _insert_credential(engine, made["legacy"], "redmine")
            return await _refused(engine, made["jira"], "jira")

        assert _run(url, before), "076's CHECK must refuse jira — the control"

        command.upgrade(cfg, "head")
        assert _has_account_column(url) == 1

        async def after(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            servicer = StateServiceImpl(
                StateRepository(async_sessionmaker(engine, expire_on_commit=False)),
                system_config_cipher=_CIPHER,
            )
            legacy = await servicer.get_ticket_credential(
                GetTicketCredentialRequest(user_id=made["legacy"], provider="redmine"),
            )
            saved = await servicer.upsert_ticket_credential(UpsertTicketCredentialRequest(
                user_id=made["jira"], provider="jira", base_url="https://acme.atlassian.net",
                account=" dev@acme.example ", api_key="ATATT-token",
            ))
            read = await servicer.get_ticket_credential(
                GetTicketCredentialRequest(user_id=made["jira"], provider="jira"),
            )
            # The same person moves to their Data Center: a personal access token, no email.
            # The pair is replaced whole — the old email kept beside the new token would make
            # the adapter sign in to Cloud with a Data Center token.
            await servicer.upsert_ticket_credential(UpsertTicketCredentialRequest(
                user_id=made["jira"], provider="jira", base_url="https://jira.acme.example",
                account="", api_key="dc-pat",
            ))
            moved = await servicer.get_ticket_credential(
                GetTicketCredentialRequest(user_id=made["jira"], provider="jira"),
            )
            return {
                "legacy": legacy, "saved": saved.entry, "read": read, "moved": moved,
                "unknown_refused": await _refused(engine, made["legacy"], "youtrack"),
            }

        got = _run(url, after)
        assert got["legacy"].found and got["legacy"].entry.account == ""
        assert got["legacy"].api_key == "secret"
        assert got["saved"].account == "dev@acme.example"
        assert (got["read"].entry.account, got["read"].api_key) == (
            "dev@acme.example", "ATATT-token",
        )
        assert (got["moved"].entry.base_url, got["moved"].entry.account, got["moved"].api_key) == (
            "https://jira.acme.example", "", "dc-pat",
        ), "a second save replaces the account with the secret, never keeps the old one"
        assert got["unknown_refused"]

        with pytest.raises(RuntimeError, match="cannot downgrade below 077"):
            command.downgrade(cfg, "076")

        async def drop_jira(engine: Any) -> None:  # noqa: ANN401
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM ticket_credential WHERE provider = 'jira'"))

        _run(url, drop_jira)
        command.downgrade(cfg, "076")
        assert _has_account_column(url) == 0

        async def downgraded(engine: Any) -> bool:  # noqa: ANN401
            return await _refused(engine, made["jira"], "jira")

        assert _run(url, downgraded), "after the downgrade the CHECK refuses jira again"
    finally:
        _reset_public_schema(url)
