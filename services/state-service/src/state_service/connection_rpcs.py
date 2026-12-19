"""The RPCs over a user's connections: tokens, forge credentials (ADR-213), installations, OAuth state.

A class of its own, mixed into `servicer.StateServiceImpl`, which only assembles the areas. Thin, as
every handler there: the storage is `connection_storage`'s, which forges may be connected how is the
shared list's (`ai_council_shared.forge_providers`).

The token RPCs serve document sources too (Google Drive keeps its token in the same table), so
they do not require ``provider`` to be a forge; the forge-credential RPCs do.
"""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ConsumeOAuthStateRequest,
    ConsumeOAuthStateResponse,
    CreateOAuthStateRequest,
    CreateOAuthStateResponse,
    DeleteForgeCredentialRequest,
    DeleteForgeCredentialResponse,
    DeleteForgeInstallationRequest,
    DeleteForgeInstallationResponse,
    DeleteUserOAuthTokenRequest,
    DeleteUserOAuthTokenResponse,
    FindForgeInstallationsRequest,
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    ListForgeDestinationsRequest,
    ListForgeDestinationsResponse,
    ListForgeInstallationsRequest,
    ListForgeInstallationsResponse,
    UpsertForgeCredentialRequest,
    UpsertForgeCredentialResponse,
    UpsertForgeInstallationRequest,
    UpsertForgeInstallationResponse,
    UpsertForgeTokenConnectionRequest,
    UpsertForgeTokenConnectionResponse,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ForgeInstallation as ProtoForgeInstallation,
)
from ai_council_proto.ai_council.state.v1 import (
    OAuthState as ProtoOAuthState,
)
from ai_council_proto.ai_council.state.v1 import UserOAuthToken as ProtoUserOAuthToken
from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS, AuthMethod, forge_provider

from state_service.connection_storage import ForgeConnectionChangedError, StoredToken
from state_service.crypto import SystemConfigCipher
from state_service.models import (
    ForgeInstallation,
    OAuthState,
)

if TYPE_CHECKING:
    from state_service.crypto import SystemConfigCipher
    from state_service.models import ForgeCredential, UserOAuthToken
    from state_service.repository import StateRepository

# Forge-credential rows exist for exactly the forges in the shared list.
_FORGE_CREDENTIAL_PROVIDERS = FORGE_PROVIDER_KEYS


def _forge_installation_to_proto(row: ForgeInstallation) -> ProtoForgeInstallation:
    """Map an ORM :class:`ForgeInstallation` to the proto message.

    ``repos`` is stored as JSONB at the DB layer and re-serialised to a
    JSON string on the wire so downstream callers parse it with the same
    JSON shape regardless of backend.  ``created_at`` zero when missing.
    """
    created = (
        Timestamp(seconds=int(row.created_at.timestamp()))
        if row.created_at else Timestamp()
    )
    return ProtoForgeInstallation(
        id=row.id,
        user_id=row.user_id,
        provider=row.provider,
        installation_id=row.installation_id,
        repos_json=json.dumps(row.repos if row.repos is not None else []),
        created_at=created,
    )


def _oauth_state_to_proto(row: OAuthState) -> ProtoOAuthState:
    """Map an ORM :class:`OAuthState` to the proto message.

    ``pkce_verifier`` is nullable at the DB layer (GitHub App flow
    omits PKCE); wire form is empty string.  ``consumed_at`` zero
    indicates a still-pending nonce.
    """
    created = (
        Timestamp(seconds=int(row.created_at.timestamp()))
        if row.created_at else Timestamp()
    )
    consumed = (
        Timestamp(seconds=int(row.consumed_at.timestamp()))
        if row.consumed_at else Timestamp()
    )
    return ProtoOAuthState(
        state=row.state,
        user_id=row.user_id,
        provider=row.provider,
        pkce_verifier=row.pkce_verifier or "",
        created_at=created,
        consumed_at=consumed,
    )


#: The most installation ids one ``FindForgeInstallations`` call may ask about. A GitHub App
#: on one deployment has a handful of installations; the cap keeps the ``IN`` list — and the
#: answer — bounded whatever a caller sends, and a caller with more asks in slices.
FIND_FORGE_INSTALLATIONS_MAX = 1000


class ConnectionRpcs:
    """Get, upsert and delete of the token, forge-credential and installation rows; the OAuth state."""

    _repo: StateRepository
    _system_config_cipher: SystemConfigCipher | None

    async def list_forge_destinations(
        self, _request: ListForgeDestinationsRequest,
    ) -> AsyncIterator[ListForgeDestinationsResponse]:
        async for page in self._repo.forge_destination_pages():
            yield page

    async def get_user_o_auth_token(
        self,
        get_user_o_auth_token_request: GetUserOAuthTokenRequest,
    ) -> GetUserOAuthTokenResponse:
        """Fetch the encrypted token row for (user_id, provider)."""
        req = get_user_o_auth_token_request
        _require_user_id_and_provider(req.user_id, req.provider)
        row = await self._repo.get_user_oauth_token(req.user_id, req.provider, req.expected_forge_revision)
        if row is None:
            return GetUserOAuthTokenResponse(found=False)
        return GetUserOAuthTokenResponse(
            token=_oauth_token_to_proto(row),
            found=True,
        )

    async def upsert_user_o_auth_token(
        self, upsert_user_o_auth_token_request: UpsertUserOAuthTokenRequest,
    ) -> UpsertUserOAuthTokenResponse:
        """Insert or update the sealed token row; an empty account keeps the stored one."""
        req = upsert_user_o_auth_token_request
        _require_user_id_and_provider(req.user_id, req.provider)
        token = _stored_token(req)
        if (req.provider in FORGE_PROVIDER_KEYS and AuthMethod.OAUTH_APP in forge_provider(req.provider).auth_methods
                and (not token.expected_revision or not token.forge_binding)):
            raise _invalid("OAuth exchange requires a current forge application")
        try:
            row = await self._repo.upsert_user_oauth_token(user_id=req.user_id, provider=req.provider, token=token)
        except ForgeConnectionChangedError as exc:
            raise grpclib.GRPCError(
                grpclib.Status.FAILED_PRECONDITION, "Forge connection changed — reconnect",
            ) from exc
        return UpsertUserOAuthTokenResponse(token=_oauth_token_to_proto(row))

    async def delete_user_o_auth_token(
        self,
        delete_user_o_auth_token_request: DeleteUserOAuthTokenRequest,
    ) -> DeleteUserOAuthTokenResponse:
        """Delete the token row for (user_id, provider)."""
        req = delete_user_o_auth_token_request
        _require_user_id_and_provider(req.user_id, req.provider)
        deleted = await self._repo.delete_user_oauth_token(req.user_id, req.provider)
        return DeleteUserOAuthTokenResponse(deleted=deleted)

    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        """The row, and — for an application — its decrypted secret, for INTERNAL callers."""
        req = get_forge_credential_request
        _require_forge_credential_key(req.user_id, req.provider)
        row = await self._repo.get_forge_credential(req.user_id, req.provider)
        if row is None:
            return GetForgeCredentialResponse(found=False)
        secret = ""
        if row.client_secret_enc is not None:
            try:
                secret = self._cipher().decrypt(row.client_secret_enc)
            except ValueError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.FAILED_PRECONDITION,
                    f"forge_credential[{req.user_id}/{req.provider}] decryption failed: {exc}",
                ) from exc
        return GetForgeCredentialResponse(
            found=True, entry=_forge_credential_to_proto(row), client_secret=secret,
        )

    async def upsert_forge_credential(
        self, upsert_forge_credential_request: UpsertForgeCredentialRequest,
    ) -> UpsertForgeCredentialResponse:
        """The user's own OAuth application; a token they had pasted for the forge goes."""
        req = upsert_forge_credential_request
        _require_forge_credential_key(req.user_id, req.provider)
        _require_oauth_application(req)
        row = await self._repo.upsert_forge_credential(
            user_id=req.user_id,
            provider=req.provider,
            client_id=req.client_id,
            client_secret_enc=self._cipher().encrypt(req.client_secret),
            base_url=req.base_url or None,
        )
        return UpsertForgeCredentialResponse(entry=_forge_credential_to_proto(row))

    async def delete_forge_credential(
        self, delete_forge_credential_request: DeleteForgeCredentialRequest,
    ) -> DeleteForgeCredentialResponse:
        req = delete_forge_credential_request
        _require_forge_credential_key(req.user_id, req.provider)
        deleted = await self._repo.delete_forge_credential(
            req.user_id, req.provider,
        )
        return DeleteForgeCredentialResponse(deleted=deleted)

    async def upsert_forge_token_connection(
        self, upsert_forge_token_connection_request: UpsertForgeTokenConnectionRequest,
    ) -> UpsertForgeTokenConnectionResponse:
        """A connection made with a pasted token: both rows in one transaction."""
        req = upsert_forge_token_connection_request
        _require_token_connection(req)
        credential, token = await self._repo.upsert_forge_token_connection(
            user_id=req.user_id, provider=req.provider, base_url=req.base_url or None,
            token=_stored_token(req),
        )
        return UpsertForgeTokenConnectionResponse(
            entry=_forge_credential_to_proto(credential), token=_oauth_token_to_proto(token),
        )

    def _cipher(self) -> SystemConfigCipher:
        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "forge credential encryption keys are not configured "
                "(set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)",
            )
        return self._system_config_cipher

    async def upsert_forge_installation(
        self,
        upsert_forge_installation_request: UpsertForgeInstallationRequest,
    ) -> UpsertForgeInstallationResponse:
        """Idempotent upsert — same (provider, installation_id) updates in place."""
        req = upsert_forge_installation_request
        _require_user_id_and_provider(req.user_id, req.provider)
        if not req.installation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "installation_id is required",
            )
        repos: object = []
        if req.repos_json:
            try:
                repos = json.loads(req.repos_json)
            except json.JSONDecodeError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    f"Invalid repos_json: {exc}",
                ) from exc
        row = await self._repo.upsert_forge_installation(
            user_id=req.user_id,
            provider=req.provider,
            installation_id=req.installation_id,
            repos=repos,
        )
        return UpsertForgeInstallationResponse(
            installation=_forge_installation_to_proto(row),
        )

    async def list_forge_installations(
        self,
        list_forge_installations_request: ListForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        """List installations for (user_id, provider); empty list when none."""
        req = list_forge_installations_request
        _require_user_id_and_provider(req.user_id, req.provider)
        rows = await self._repo.list_forge_installations(req.user_id, req.provider)
        return ListForgeInstallationsResponse(
            installations=[_forge_installation_to_proto(row) for row in rows],
        )

    async def find_forge_installations(
        self,
        find_forge_installations_request: FindForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        """The recorded rows among the given installation ids, whoever recorded them (ADR-172).

        What it does NOT do: list every row. No ids answer an empty list without a read — an
        empty filter widening into "all" is the ambiguity ADR-065 removed from tenant filters.
        """
        req = find_forge_installations_request
        if not req.provider:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "provider is required",
            )
        if len(req.installation_ids) > FIND_FORGE_INSTALLATIONS_MAX:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"{len(req.installation_ids)} installation ids in one call; at most "
                f"{FIND_FORGE_INSTALLATIONS_MAX} — ask in slices",
            )
        if not req.installation_ids:
            return ListForgeInstallationsResponse(installations=[])
        rows = await self._repo.find_forge_installations(
            req.provider, list(req.installation_ids),
        )
        return ListForgeInstallationsResponse(
            installations=[_forge_installation_to_proto(row) for row in rows],
        )

    async def delete_forge_installation(
        self,
        delete_forge_installation_request: DeleteForgeInstallationRequest,
    ) -> DeleteForgeInstallationResponse:
        """Delete by (provider, installation_id); returns whether a row existed."""
        req = delete_forge_installation_request
        if not req.provider:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "provider is required",
            )
        if not req.installation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "installation_id is required",
            )
        deleted = await self._repo.delete_forge_installation(
            req.provider, req.installation_id,
        )
        return DeleteForgeInstallationResponse(deleted=deleted)

    async def create_o_auth_state(
        self,
        create_o_auth_state_request: CreateOAuthStateRequest,
    ) -> CreateOAuthStateResponse:
        """Persist a PKCE/CSRF state nonce for an in-flight OAuth flow."""
        req = create_o_auth_state_request
        if not req.state:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "state is required",
            )
        _require_user_id_and_provider(req.user_id, req.provider)
        row = await self._repo.create_oauth_state(
            state=req.state,
            user_id=req.user_id,
            provider=req.provider,
            # Protobuf string default is "" — treat as null at the repo.
            pkce_verifier=req.pkce_verifier or None,
        )
        return CreateOAuthStateResponse(state_row=_oauth_state_to_proto(row))

    async def consume_o_auth_state(
        self,
        consume_o_auth_state_request: ConsumeOAuthStateRequest,
    ) -> ConsumeOAuthStateResponse:
        """Atomically consume-and-return a state nonce; idempotent guard."""
        req = consume_o_auth_state_request
        if not req.state:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "state is required",
            )
        row = await self._repo.consume_oauth_state(req.state)
        if row is None:
            # Unknown state OR already-consumed — callers distinguish
            # via ``found=false``.  Replay protection for free.
            return ConsumeOAuthStateResponse(found=False)
        return ConsumeOAuthStateResponse(
            state_row=_oauth_state_to_proto(row),
            found=True,
        )


def _require_user_id_and_provider(user_id: str, provider: str) -> None:
    """Guard clause for the RPCs keyed on (user_id, provider)."""
    if not user_id:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "user_id is required",
        )
    if not provider:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "provider is required",
        )


def _require_forge_credential_key(user_id: str, provider: str) -> None:
    """Validate the ``(user_id, provider)`` key for a forge-credential RPC."""
    if not user_id:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "user_id is required",
        )
    if provider not in _FORGE_CREDENTIAL_PROVIDERS:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"unsupported forge provider: {provider!r}",
        )


def _invalid(message: str) -> grpclib.GRPCError:
    return grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, message)


def _require_instance(provider: str, base_url: str, what: str) -> None:
    spec = forge_provider(provider)
    if spec.needs_instance_url and not base_url:
        raise _invalid(
            f"base_url is required for {provider} — a {spec.display_name} "
            f"{what} belongs to the instance that issued it",
        )


def _require_oauth_application(req: UpsertForgeCredentialRequest) -> None:
    """The OAuth application a forge credential names: its pair, and the instance it is from.

    An application's client_id is issued BY an instance and is unusable without it — storing
    one alone is what made "which instance is this app from?" unanswerable. A forge whose
    instance the deployment knows (the GitHub App model) is never asked for one.
    """
    for value, name in ((req.client_id, "client_id"), (req.client_secret, "client_secret")):
        if not value:
            raise _invalid(f"{name} is required")
    _require_instance(req.provider, req.base_url, "OAuth application")


def _require_token_connection(req: UpsertForgeTokenConnectionRequest) -> None:
    """A pasted token is stored only for a forge the shared list says is connected that way."""
    _require_forge_credential_key(req.user_id, req.provider)
    methods = forge_provider(req.provider).auth_methods
    if AuthMethod.PERSONAL_TOKEN not in methods:
        raise _invalid(
            f"{req.provider} is not connected with a pasted token "
            f"(it is connected by: {', '.join(sorted(methods))})",
        )
    _require_instance(req.provider, req.base_url, "token")
    if not req.forge_binding:
        raise _invalid("forge_binding is required")


def _stored_token(
    req: UpsertUserOAuthTokenRequest | UpsertForgeTokenConnectionRequest,
) -> StoredToken:
    if not req.access_token_enc:
        raise _invalid("access_token_enc is required")
    expires_at = None
    if req.expires_at and req.expires_at.seconds > 0:
        expires_at = datetime.fromtimestamp(req.expires_at.seconds, tz=UTC)
    if req.forge_binding and not re.fullmatch("[0-9a-f]{64}", req.forge_binding):
        raise _invalid("Invalid forge_binding")
    return StoredToken(
        forge_binding=req.forge_binding,
        expected_revision=getattr(req, "expected_forge_revision", ""),
        expected_access_token_enc=getattr(req, "expected_access_token_enc", b""),
        access_token_enc=req.access_token_enc,
        # Protobuf bytes default to b"" — empty is "no refresh token", not a zero-length
        # ciphertext. A token-connection request carries none at all.
        refresh_token_enc=getattr(req, "refresh_token_enc", b"") or None,
        expires_at=expires_at,
        scopes=list(req.scopes),
        account_username=req.account_username or None,
        token_login=getattr(req, "token_login", "") or None,
    )


def _timestamp(at: datetime | None) -> Timestamp:
    return Timestamp(seconds=int(at.timestamp())) if at else Timestamp()


def _oauth_token_to_proto(row: UserOAuthToken) -> ProtoUserOAuthToken:
    """Map an ORM :class:`UserOAuthToken` to the proto message.

    ``refresh_token_enc`` may be ``None`` at the DB layer (GitHub-App
    flow or providers that don't issue one); proto bytes default to
    ``b""`` so we substitute an empty string on the wire.  Callers
    distinguish via semantics — a zero-length ciphertext is not a
    plausible Fernet output.
    """
    return ProtoUserOAuthToken(
        user_id=row.user_id,
        provider=row.provider,
        access_token_enc=row.access_token_enc,
        refresh_token_enc=row.refresh_token_enc or b"",
        expires_at=_timestamp(row.expires_at),
        scopes=list(row.scopes or []),
        created_at=_timestamp(row.created_at),
        updated_at=_timestamp(row.updated_at),
        account_username=row.account_username or "",
        token_login=row.token_login or "", forge_binding=row.forge_binding or "",
    )


def _forge_credential_to_proto(row: ForgeCredential) -> ForgeCredentialEntry:
    """Project a ``ForgeCredential`` row to the wire shape — secret omitted.

    ``base_url`` travels with it: it is an address, not a credential, and the
    caller needs it to tell WHICH instance this application belongs to.
    """
    return ForgeCredentialEntry(
        user_id=row.user_id,
        provider=row.provider,
        client_id=row.client_id or "",
        has_secret=bool(row.client_secret_enc),
        updated_at=Timestamp(seconds=int(row.updated_at.timestamp())),
        base_url=row.base_url or "",
        auth_method=row.auth_method, forge_revision=row.forge_revision or "",
    )


__all__ = ["ConnectionRpcs"]
