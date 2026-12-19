"""Where a user's connection to an outside system is kept: tokens, forge credentials, installations.

A class of its own, mixed into `repository.StateRepository`, which only assembles the areas. Four tables, one subject:

* ``user_oauth_token`` — the sealed token a person connected with (forges and document sources
  alike): an OAuth token the forge issued, or one the person pasted (ADR-213);
* ``forge_credential`` — HOW the person connects one forge (``auth_method``): their own OAuth
  application on the instance that issued it, or a pasted token on an instance;
* ``forge_installation`` — a GitHub App installation a person recorded, and the repositories it
  reaches;
* ``oauth_state`` — the one-time ``state`` of an OAuth flow, consumed by its callback.

What this does NOT do: decide which forges may be connected how — the servicer reads the shared
list for that — or seal anything. Token ciphertext arrives sealed by forge-service, the
application's secret by the servicer's cipher; nothing here sees a plaintext.

A delete of a forge credential or an installation writes its audit row through
`AuditStorage._delete_audited`, which this class inherits (RF-D1).
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from ai_council_proto.ai_council.state.v1 import ListForgeDestinationsResponse
from ai_council_shared.forge_destination import forge_origin
from ai_council_shared.forge_providers import AuthMethod
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import Insert, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.audit_storage import AuditStorage
from state_service.forge_destinations import destination_pages
from state_service.models import (
    AuditLog,
    ForgeCredential,
    ForgeInstallation,
    OAuthState,
    UserOAuthToken,
)


@dataclass(frozen=True, slots=True)
class StoredToken:
    """One sealed token as it is written to ``user_oauth_token``.

    ``account_username`` ``None`` keeps the name the row already has: a refresh rotates the
    token, not the account it belongs to. ``token_login`` is written as given every time —
    only a pasted token has one, and a pasted token is never refreshed.
    """

    access_token_enc: bytes
    refresh_token_enc: bytes | None
    expires_at: datetime | None
    scopes: Sequence[str]
    account_username: str | None = None
    token_login: str | None = None
    forge_binding: str = ""
    expected_revision: str = ""
    expected_access_token_enc: bytes = b""


class ForgeConnectionChangedError(Exception):
    """The transaction no longer belongs to the connection that started the exchange."""



class ConnectionStorage(AuditStorage):
    """The token, forge-credential, installation and OAuth-state rows, over the session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    def forge_destination_pages(self) -> AsyncIterator[ListForgeDestinationsResponse]:
        return destination_pages(self._session_factory)

    async def get_user_oauth_token(
        self,
        user_id: str,
        provider: str,
        expected_revision: str = "",
    ) -> UserOAuthToken | None:
        """A bound lookup reads both halves in the same statement."""
        stmt = _token_row(user_id, provider)
        if expected_revision:
            stmt = stmt.where(select(ForgeCredential.user_id).where(
                ForgeCredential.user_id == user_id, ForgeCredential.provider == provider,
                ForgeCredential.forge_revision == expected_revision,
            ).exists())
        async with self._session_factory() as session:
            return (await session.execute(stmt)).scalar_one_or_none()

    async def upsert_user_oauth_token(
        self, *, user_id: str, provider: str, token: StoredToken,
    ) -> UserOAuthToken:
        """Insert or update the sealed token row for a user+provider; the row as stored."""
        async with self._session_factory() as session:
            if token.expected_revision:
                await _require_current(session, (user_id, provider), token)
            result = await session.execute(_token_upsert(user_id, provider, token).returning(UserOAuthToken))
            row = result.scalar_one()
            await session.commit()
            return row

    async def get_forge_credential(
        self,
        user_id: str,
        provider: str,
    ) -> ForgeCredential | None:
        """Fetch the per-user OAuth-app credential row for user+provider.

        Returns ``None`` when the user has not registered their own
        application for this provider.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ForgeCredential).where(
                    ForgeCredential.user_id == user_id,
                    ForgeCredential.provider == provider,
                ),
            )
            return result.scalar_one_or_none()

    async def upsert_forge_credential(
        self, *, user_id: str, provider: str, client_id: str, client_secret_enc: bytes,
        base_url: str | None = None,
    ) -> ForgeCredential:
        """The person's own OAuth application, with the instance that issued it.

        Only a repeat save of the same application keeps its token.
        """
        values = {
            "auth_method": AuthMethod.OAUTH_APP.value, "client_id": client_id,
            "client_secret_enc": client_secret_enc, "base_url": base_url, "forge_revision": str(uuid4()),
        }
        async with self._session_factory() as session:
            existing = await _credential_row(session, user_id, provider)
            keep_token = _same_application(existing, client_id, base_url)
            # Even competing first writes must acquire the unique key before clearing a token.
            await _write_credential(session, (user_id, provider), values, existing)
            if not keep_token:
                await session.execute(delete(UserOAuthToken).where(
                    UserOAuthToken.user_id == user_id, UserOAuthToken.provider == provider,
                ))
            credential = await _stored_credential(session, user_id, provider)
            await session.commit()
            return credential

    async def upsert_forge_token_connection(
        self, *, user_id: str, provider: str, base_url: str | None, token: StoredToken,
    ) -> tuple[ForgeCredential, UserOAuthToken]:
        """A connection made with a pasted token: the credential row naming the instance and
        the sealed token beside it, in ONE transaction — written apart, a failure between the
        two would leave a credential with no token or a token under an application's row."""
        values = {
            "forge_revision": str(uuid4()), "auth_method": AuthMethod.PERSONAL_TOKEN.value, "client_id": None,
            "client_secret_enc": None, "base_url": base_url,
        }
        async with self._session_factory() as session:
            existing = await _credential_row(session, user_id, provider)
            await _write_credential(session, (user_id, provider), values, existing)
            result = await session.execute(_token_upsert(user_id, provider, token).returning(UserOAuthToken))
            stored = result.scalar_one()
            credential = await _stored_credential(session, user_id, provider)
            await session.commit()
            return credential, stored

    @staticmethod
    def _forge_credential_audit(row: ForgeCredential) -> dict[str, object]:
        """Auditable shape of a credential row — NEVER the secret.

        `client_secret_enc` is Fernet ciphertext, and ciphertext in an audit row is
        still the secret: the audit log is read by operators and shipped in backups,
        neither of which the secret's threat model allows. `has_secret` answers the
        only question an investigation asks — was the row complete — without carrying
        the value.
        """
        return _credential_audit({
            "auth_method": row.auth_method, "client_id": row.client_id,
            "base_url": row.base_url, "client_secret_enc": row.client_secret_enc,
        })

    async def delete_user_oauth_token(
        self,
        user_id: str,
        provider: str,
    ) -> bool:
        """Also invalidate pending exchanges, even if the first callback has not landed."""
        async def disconnect(session: AsyncSession) -> UserOAuthToken | None:
            current = await _credential_row(session, user_id, provider)
            if current is not None:
                current.forge_revision = str(uuid4())
            row = (await session.execute(_token_row(user_id, provider).with_for_update())).scalar_one_or_none()
            if current is not None and row is None:
                await session.commit()
            return row

        return await self._delete_audited(
            stmt=disconnect,
            entity_type="user_oauth_token",
            entity_id=f"{user_id}:{provider}",
            actor_id=user_id,
            redact=lambda row: {
                "scopes": list(row.scopes or []),
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                "has_access_token": bool(row.access_token_enc),
                "has_refresh_token": bool(row.refresh_token_enc),
            },
        )

    async def backfill_forge_credential_base_url(
        self,
        provider: str,
        base_url: str,
    ) -> int:
        """Set ``base_url`` on rows of ``provider`` that have none; return count.

        The data half of migration 044 (see
        ``state_service.main._migrate_global_gitlab_base_url``). Deliberately
        skips rows that already carry a value so re-running is harmless and a
        user who has re-registered against another instance is not dragged back
        to the deployment's old one.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(ForgeCredential)
                .where(
                    ForgeCredential.provider == provider,
                    or_(
                        ForgeCredential.base_url.is_(None),
                        ForgeCredential.base_url == "",
                    ),
                )
                .values(base_url=base_url),
            )
            await session.commit()
            # CursorResult on an UPDATE; the base Result Protocol pyright sees
            # does not declare rowcount.
            return int(getattr(result, "rowcount", 0) or 0)

    async def delete_forge_credential(
        self,
        user_id: str,
        provider: str,
    ) -> bool:
        """Delete the per-user credential row; returns True if one existed.

        Audited. Forge credentials vanished twice in two days (2026-08-22..23) and the
        investigation could not say when, by whom, or through which path — this table
        was the only credential store writing no audit row, so a deletion left the
        database indistinguishable from one where the credential had never been saved.
        """
        return await self._delete_audited(
            stmt=select(ForgeCredential).where(
                ForgeCredential.user_id == user_id,
                ForgeCredential.provider == provider,
            ),
            entity_type="forge_credential",
            entity_id=f"{user_id}:{provider}",
            actor_id=user_id,
            redact=self._forge_credential_audit,
        )

    async def upsert_forge_installation(
        self,
        *,
        user_id: str,
        provider: str,
        installation_id: str,
        repos: object,
    ) -> ForgeInstallation:
        """Idempotent insert/update of a forge_installation row.

        Uses ``INSERT ... ON CONFLICT (provider, installation_id) DO
        UPDATE`` — the migration-007 UNIQUE constraint is the conflict
        target.  ``repos`` is whatever the caller parsed out of the
        provider's response; stored as JSONB.
        """
        from sqlalchemy.dialects.postgresql import insert

        stmt = insert(ForgeInstallation).values(
            user_id=user_id,
            provider=provider,
            installation_id=installation_id,
            repos=repos,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["provider", "installation_id"],
            set_={
                "user_id": stmt.excluded.user_id,
                "repos": stmt.excluded.repos,
            },
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
            result = await session.execute(
                select(ForgeInstallation).where(
                    ForgeInstallation.provider == provider,
                    ForgeInstallation.installation_id == installation_id,
                ),
            )
            return result.scalar_one()

    async def list_forge_installations(
        self,
        user_id: str,
        provider: str,
    ) -> Sequence[ForgeInstallation]:
        """All installations for (user_id, provider); empty when none."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(ForgeInstallation)
                .where(
                    ForgeInstallation.user_id == user_id,
                    ForgeInstallation.provider == provider,
                )
                .order_by(ForgeInstallation.created_at.asc()),
            )
            return result.scalars().all()

    async def find_forge_installations(
        self,
        provider: str,
        installation_ids: Sequence[str],
    ) -> Sequence[ForgeInstallation]:
        """The recorded rows among ``installation_ids``, whoever recorded them (ADR-172).

        No ids find nothing: the filter never widens into "every row".
        """
        if not installation_ids:
            return []
        async with self._session_factory() as session:
            result = await session.execute(
                select(ForgeInstallation)
                .where(
                    ForgeInstallation.provider == provider,
                    ForgeInstallation.installation_id.in_(list(installation_ids)),
                )
                .order_by(ForgeInstallation.created_at.asc()),
            )
            return result.scalars().all()

    async def delete_forge_installation(
        self,
        provider: str,
        installation_id: str,
    ) -> bool:
        """Delete by the provider-unique (provider, installation_id) pair. Audited.

        `scalar_one_or_none` is safe here precisely because of that uniqueness —
        `uq_forge_installation_provider_install` — so loading the row before removing
        it cannot silently drop a second match the bulk DELETE would have taken.
        """
        return await self._delete_audited(
            stmt=select(ForgeInstallation).where(
                ForgeInstallation.provider == provider,
                ForgeInstallation.installation_id == installation_id,
            ),
            entity_type="forge_installation",
            entity_id=f"{provider}:{installation_id}",
            # This method is not told who is deleting; `owner_id` below is whose
            # installation it was, which is a different question.
            actor_id=None,
            redact=lambda row: {
                "owner_id": row.user_id,
                "installation_id": row.installation_id,
                "repo_count": len(row.repos or []),
            },
        )

    async def create_oauth_state(
        self,
        *,
        state: str,
        user_id: str,
        provider: str,
        pkce_verifier: str | None,
    ) -> OAuthState:
        """Persist a PKCE/CSRF state nonce for an in-flight OAuth flow."""
        async with self._session_factory() as session:
            row = OAuthState(
                state=state,
                user_id=user_id,
                provider=provider,
                pkce_verifier=pkce_verifier or None,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def consume_oauth_state(self, state: str) -> OAuthState | None:
        """Atomically mark-consumed and return the state nonce row.

        Uses ``UPDATE ... WHERE state = :s AND consumed_at IS NULL
        RETURNING *`` so the fetch and the mark happen in one DB
        round-trip: a second caller with the same state sees no match
        (``None``) even if the row still exists in the table.  This is
        the replay-protection invariant — consuming a state is
        idempotent from the caller's perspective only on the *first*
        call.
        """
        async with self._session_factory() as session:
            stmt = (
                update(OAuthState)
                .where(
                    OAuthState.state == state,
                    OAuthState.consumed_at.is_(None),
                )
                .values(consumed_at=func.now())
                .returning(OAuthState)
            )
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            await session.commit()
            return row


def _credential_audit(fields: Mapping[str, object]) -> dict[str, object]:
    return {
        "auth_method": fields["auth_method"],
        "client_id": fields["client_id"],
        "base_url": fields["base_url"],
        "has_secret": bool(fields["client_secret_enc"]),
    }


def _token_row(user_id: str, provider: str):  # noqa: ANN202 — a Select of one model
    return select(UserOAuthToken).where(
        UserOAuthToken.user_id == user_id, UserOAuthToken.provider == provider,
    )


def _token_upsert(user_id: str, provider: str, token: StoredToken) -> Insert:
    stmt = insert(UserOAuthToken).values(
        user_id=user_id, provider=provider,
        access_token_enc=token.access_token_enc, refresh_token_enc=token.refresh_token_enc,
        expires_at=token.expires_at, scopes=list(token.scopes),
        account_username=token.account_username, token_login=token.token_login,
        forge_binding=token.forge_binding or None,
    )
    return stmt.on_conflict_do_update(
        index_elements=["user_id", "provider"],
        set_={
            "access_token_enc": stmt.excluded.access_token_enc,
            "refresh_token_enc": stmt.excluded.refresh_token_enc,
            "expires_at": stmt.excluded.expires_at,
            "scopes": stmt.excluded.scopes,
            "account_username": func.coalesce(
                stmt.excluded.account_username, UserOAuthToken.account_username,
            ),
            "token_login": stmt.excluded.token_login,
            "forge_binding": stmt.excluded.forge_binding,
            "updated_at": func.now(),
        },
    )


def _same_application(existing: ForgeCredential | None, client_id: str, base: str | None) -> bool:
    if existing is None or existing.auth_method != AuthMethod.OAUTH_APP or existing.client_id != client_id:
        return False
    try:
        return forge_origin(existing.base_url or "") == forge_origin(base or "")
    except ValueError:
        return False


async def _require_current(session: AsyncSession, key: tuple[str, str], token: StoredToken) -> None:
    app = await _credential_row(session, *key)
    if app is None or app.auth_method != AuthMethod.OAUTH_APP or app.forge_revision != token.expected_revision:
        raise ForgeConnectionChangedError
    if token.expected_access_token_enc:
        current = (await session.execute(_token_row(*key).with_for_update())).scalar_one_or_none()
        if current is None or current.access_token_enc != token.expected_access_token_enc:
            raise ForgeConnectionChangedError


async def _credential_row(
    session: AsyncSession, user_id: str, provider: str,
) -> ForgeCredential | None:
    return (await session.execute(select(ForgeCredential).where(
        ForgeCredential.user_id == user_id, ForgeCredential.provider == provider,
    ).with_for_update())).scalar_one_or_none()


async def _stored_credential(session: AsyncSession, user_id: str, provider: str) -> ForgeCredential:
    row = await _credential_row(session, user_id, provider)
    if row is None:
        raise RuntimeError(f"forge_credential[{user_id}/{provider}] vanished inside its own write")
    await session.refresh(row)
    return row


async def _write_credential(
    session: AsyncSession, key: tuple[str, str], values: Mapping[str, object],
    existing: ForgeCredential | None,
) -> None:
    """Upsert the credential row and its audit record in the caller's transaction.

    The record's ``before`` is read BEFORE the statement lands: the ORM object is stale the
    moment the upsert overwrites it.
    """
    user_id, provider = key
    before = ConnectionStorage._forge_credential_audit(existing) if existing else None  # noqa: SLF001
    stmt = insert(ForgeCredential).values(user_id=user_id, provider=provider, **values)
    await session.execute(stmt.on_conflict_do_update(
        index_elements=["user_id", "provider"],
        set_={**{name: getattr(stmt.excluded, name) for name in values}, "updated_at": func.now()},
    ))
    session.add(AuditLog(
        entity_type="forge_credential", entity_id=f"{user_id}:{provider}",
        # Keyed on whether a row was there, not on whether the payload is truthy: an empty
        # payload would silently become "create".
        action="update" if existing else "create", actor_id=user_id,
        # A user's own way into a forge belongs to no tenant — never the actor's active
        # company, which only says where they happened to sit (ADR-121).
        company_id=None, payload_before=before, payload_after=_credential_audit(values),
    ))


__all__ = ["ConnectionStorage", "StoredToken"]
