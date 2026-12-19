"""A connection made with a pasted token is two rows written as one (ADR-213, migration 078).

Real Postgres: the CHECK that keeps an OAuth application whole, the one transaction that writes
the credential row and the token row, and the switch back to an application that must not leave
the pasted token behind are properties of the store, which no fake can contradict.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetForgeCredentialRequest,
    GetUserOAuthTokenRequest,
    UpsertForgeCredentialRequest,
    UpsertUserOAuthTokenRequest,
)
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from sqlalchemy import delete, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from state_service.connection_storage import StoredToken
from state_service.crypto import SystemConfigCipher
from state_service.models import AuditLog, Base, ForgeCredential, User, UserOAuthToken
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


def _database_url(container: PostgresContainer) -> str:
    host = container.get_container_host_ip()
    port = container.get_exposed_port(5432)
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{host}:{port}/{container.dbname}"
    )


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def store(
    postgres_container: PostgresContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[StateRepository, async_sessionmaker[Any], str], None, None]:
    engine: AsyncEngine = create_async_engine(_database_url(postgres_container))
    user_id = str(uuid4())

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            session.add(User(
                id=user_id, email=f"pasted-{user_id[:8]}@example.test", name="P",
                password_hash="x", role="user",
            ))
            await session.commit()
        return factory

    factory = event_loop.run_until_complete(_setup())
    yield StateRepository(factory), factory, user_id

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _token(name: str | None = "jdoe", value: bytes = b"sealed-token") -> StoredToken:
    return StoredToken(
        access_token_enc=value, refresh_token_enc=None,
        expires_at=datetime.now(UTC) + timedelta(days=30), scopes=["REPO_READ"],
        account_username=name,
    )


async def _rows(factory: async_sessionmaker[Any], user_id: str) -> tuple[Any, Any, list[Any]]:
    async with factory() as session:
        cred = (await session.execute(
            select(ForgeCredential).where(ForgeCredential.user_id == user_id),
        )).scalar_one_or_none()
        token = (await session.execute(
            select(UserOAuthToken).where(UserOAuthToken.user_id == user_id),
        )).scalar_one_or_none()
        audits = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_type == "forge_credential"),
        )).scalars())
        return cred, token, audits


@pytest.mark.integration
class TestAPastedTokenConnection:
    def test_both_rows_land_together_and_the_secret_never_reaches_the_audit(
        self, store: tuple[StateRepository, async_sessionmaker[Any], str],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        repo, factory, user_id = store

        async def run() -> tuple[Any, Any, list[Any]]:
            await repo.upsert_forge_token_connection(
                user_id=user_id, provider="gitlab", base_url="https://git.example.test",
                token=_token(),
            )
            return await _rows(factory, user_id)

        cred, token, audits = event_loop.run_until_complete(run())
        assert (cred.auth_method, cred.client_id, cred.client_secret_enc, cred.base_url) == (
            "personal_token", None, None, "https://git.example.test",
        )
        assert (token.access_token_enc, token.refresh_token_enc, token.account_username) == (
            b"sealed-token", None, "jdoe",
        )
        assert [a.payload_after["auth_method"] for a in audits] == ["personal_token"]
        assert "sealed-token" not in repr([a.payload_after for a in audits])

    def test_an_application_saved_afterwards_takes_the_pasted_token_with_it(
        self, store: tuple[StateRepository, async_sessionmaker[Any], str],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The pasted token is not the application's token: keeping it would let the next
        refresh run an application's exchange over a token it never issued."""
        repo, factory, user_id = store

        async def run() -> tuple[Any, Any, list[Any]]:
            await repo.upsert_forge_token_connection(
                user_id=user_id, provider="gitlab", base_url="https://git.example.test",
                token=_token(),
            )
            await repo.upsert_forge_credential(
                user_id=user_id, provider="gitlab", client_id="cid",
                client_secret_enc=b"sealed-secret", base_url="https://git.example.test",
            )
            return await _rows(factory, user_id)

        cred, token, _ = event_loop.run_until_complete(run())
        assert (cred.auth_method, cred.client_id) == ("oauth_app", "cid")
        assert token is None

    def test_an_application_saved_again_keeps_the_token_it_issued(
        self, store: tuple[StateRepository, async_sessionmaker[Any], str],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Control for the test above: a secret rotation preserves the same application."""
        repo, factory, user_id = store

        async def run() -> tuple[Any, Any, list[Any]]:
            await repo.upsert_forge_credential(
                user_id=user_id, provider="gitlab", client_id="cid",
                client_secret_enc=b"s", base_url="https://git.example.test",
            )
            await repo.upsert_user_oauth_token(
                user_id=user_id, provider="gitlab", token=_token(name=None),
            )
            await repo.upsert_forge_credential(
                user_id=user_id, provider="gitlab", client_id="cid",
                client_secret_enc=b"s2", base_url="https://git.example.test",
            )
            return await _rows(factory, user_id)

        cred, token, _ = event_loop.run_until_complete(run())
        assert cred.client_id == "cid"
        assert token is not None

    def test_a_refresh_without_a_name_keeps_the_name_the_row_has(
        self, store: tuple[StateRepository, async_sessionmaker[Any], str],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        repo, factory, user_id = store

        async def run() -> list[str | None]:
            names: list[str | None] = []
            for name in ("jdoe", None, "jroe"):
                row = await repo.upsert_user_oauth_token(
                    user_id=user_id, provider="gitlab", token=_token(name=name),
                )
                names.append(row.account_username)
            return names

        assert event_loop.run_until_complete(run()) == ["jdoe", "jdoe", "jroe"]

    def test_a_bitbucket_cloud_token_keeps_the_login_it_is_signed_with(
        self, store: tuple[StateRepository, async_sessionmaker[Any], str],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Migration 080 / ADR-213: Bitbucket Cloud presents an API token with the Atlassian
        account email. Stored with the token, read back with it; and an OAuth token written over
        it later carries none — a refresh is never signed with a pasted token's login."""
        repo, factory, user_id = store
        pasted = StoredToken(
            access_token_enc=b"sealed", refresh_token_enc=None, expires_at=None, scopes=[],
            account_username="jdoe", token_login="jane@example.test",
        )

        async def run() -> tuple[str | None, str | None, str | None]:
            await repo.upsert_forge_token_connection(
                user_id=user_id, provider="bitbucket", base_url="https://bitbucket.org", token=pasted,
            )
            stored = (await _rows(factory, user_id))[1]
            read = await repo.get_user_oauth_token(user_id, "bitbucket")
            oauth = await repo.upsert_user_oauth_token(user_id=user_id, provider="bitbucket", token=_token())
            return stored.token_login, read.token_login if read else None, oauth.token_login

        assert event_loop.run_until_complete(run()) == ("jane@example.test", "jane@example.test", None)

    def test_an_application_row_without_its_pair_is_refused_by_the_database(
        self, store: tuple[StateRepository, async_sessionmaker[Any], str],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, factory, user_id = store

        async def run() -> None:
            async with factory() as session:
                session.add(ForgeCredential(
                    user_id=user_id, provider="gitlab", auth_method="oauth_app",
                    client_id=None, client_secret_enc=None, base_url="https://x.test",
                ))
                await session.commit()

        with pytest.raises(IntegrityError, match="ck_forge_credential_application_is_whole"):
            event_loop.run_until_complete(run())


def _rpc(repo: StateRepository) -> StateServiceImpl:
    return StateServiceImpl(repo, system_config_cipher=SystemConfigCipher([Fernet.generate_key().decode()]))


async def _save(api: StateServiceImpl, user: str, url: str, client: str) -> str:
    entry = (await api.upsert_forge_credential(UpsertForgeCredentialRequest(
        user_id=user, provider="gitlab", base_url=url, client_id=client, client_secret="fixture",
    ))).entry
    assert entry.forge_revision
    return entry.forge_revision


@pytest.mark.integration
@pytest.mark.parametrize("change", ["url", "client", "disconnect", "disconnect_pending", "same"])
def test_a_delayed_exchange_cannot_restore_an_old_connection(
    store: tuple[StateRepository, async_sessionmaker[Any], str], event_loop: asyncio.AbstractEventLoop, change: str,
) -> None:
    repo, _, user = store
    api = _rpc(repo)
    url = "https://git.example.test"

    async def run() -> None:
        revision = await _save(api, user, url, "app")
        req = UpsertUserOAuthTokenRequest(
            user_id=user, provider="gitlab", access_token_enc=b"first",
            expected_forge_revision=revision, forge_binding="a" * 64,
        )
        if change != "disconnect_pending":
            await api.upsert_user_o_auth_token(req)
            assert (await api.get_user_o_auth_token(GetUserOAuthTokenRequest(
                user_id=user, provider="gitlab", expected_forge_revision=revision,
            ))).token.forge_binding == req.forge_binding
        if change.startswith("disconnect"):
            assert await repo.delete_user_oauth_token(user, "gitlab") == (change == "disconnect")
        else:
            await _save(api, user, url + ("/other" if change == "url" else "/"), "new" if change == "client" else "app")
        current = await api.get_forge_credential(GetForgeCredentialRequest(user_id=user, provider="gitlab"))
        assert current.entry.forge_revision != revision
        assert await repo.get_user_oauth_token(user, "gitlab", revision) is None
        for expected in (b"", b"first"):
            req.expected_access_token_enc = expected
            req.access_token_enc = b"late"
            with pytest.raises(grpclib.GRPCError) as error:
                await api.upsert_user_o_auth_token(req)
            assert error.value.status == grpclib.Status.FAILED_PRECONDITION
        row = await repo.get_user_oauth_token(user, "gitlab")
        if change == "same":
            assert row and row.access_token_enc == b"first"
            req.expected_forge_revision = current.entry.forge_revision
            await api.upsert_user_o_auth_token(req)
            with pytest.raises(grpclib.GRPCError, match="connection changed"):
                await api.upsert_user_o_auth_token(req)
        else:
            assert row is None

    event_loop.run_until_complete(run())


@pytest.mark.integration
@pytest.mark.parametrize("history", ["same", "different", "missing"])
def test_legacy_binding_requires_unchanged_application_history(
    store: tuple[StateRepository, async_sessionmaker[Any], str], event_loop: asyncio.AbstractEventLoop, history: str,
) -> None:
    repo, factory, user = store

    def migrate(connection: Connection) -> None:
        migration = import_module("state_service.migrations.versions.088_forge_binding")
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()

    async def run() -> None:
        api = _rpc(repo)
        await _save(api, user, "https://forge.test", "app")
        await repo.upsert_user_oauth_token(user_id=user, provider="gitlab", token=_token())
        async with factory() as session:
            if history == "missing":
                await session.execute(delete(AuditLog).where(AuditLog.entity_id == f"{user}:gitlab"))
            if history == "different":
                # Preserve the old token as the pre-migration writer did.
                app = (await session.execute(select(ForgeCredential))).scalar_one()
                app.base_url = "https://other.test"
            await session.commit()
            await (await session.connection()).run_sync(migrate)
            await session.commit()
        token = await repo.get_user_oauth_token(user, "gitlab")
        assert token is not None
        assert token.forge_binding == ("legacy-audited" if history == "same" else None)

    event_loop.run_until_complete(run())
