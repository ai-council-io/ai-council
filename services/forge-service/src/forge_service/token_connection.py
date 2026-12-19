"""Connecting a forge with a token the person pasted (ConnectWithToken, ADR-213).

The road beside the OAuth application, for a forge the shared list lets people connect that
way (``AuthMethod.PERSONAL_TOKEN`` in ``ai_council_shared.forge_providers``). In order, and
each step before the next:

1. **The address is judged** (``outbound_url``): the instance is the person's to choose, so a
   probe of it is the same internal port scanner the reachability test once was. This module is
   a chokepoint in ``tests/unit/test_shared/test_outbound_chokepoints.py``.
2. **The token is asked the working path's first question** — the forge's own
   :data:`~forge_service.user_scoped.TokenVerifier`. A refusal gives safe instructions for correcting the connection.
3. **An answer that names no account is refused.** Some forges answer a request with a bad
   token as an anonymous visitor (public repositories still list); storing such a token would
   be a connection that can read only what anyone can.
4. **Only then is it stored**, sealed, with the account the forge named, in one transaction
   with the credential row (``UpsertForgeTokenConnection``), and the user's cached credential
   dropped so the next adapter is built for the token.

What it does NOT do: keep the token anywhere but the sealed row, log it, or revoke it at the
forge on disconnect — a pasted token is the person's, and only they can revoke it there.
Disconnect drops the token and keeps the credential row, as it does for an OAuth application.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import grpclib
import httpx
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import ConnectWithTokenRequest, ForgeUserConnection
from ai_council_proto.ai_council.state.v1 import (
    DeleteUserOAuthTokenRequest,
    DeleteUserOAuthTokenResponse,
    UpsertForgeTokenConnectionRequest,
    UpsertForgeTokenConnectionResponse,
    UserOAuthToken,
)
from ai_council_shared.forge_errors import ForgeFailure
from ai_council_shared.forge_providers import AuthMethod, forge_provider
from ai_council_shared.outbound_url import (
    OutboundUrlRefusedError,
    Resolver,
    resolve_outbound_url,
)

from forge_service.connection_diagnostics import ForgeConnectionError, connection_rpc_error
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.forge_build import ForgeBuild
from forge_service.forge_http import Endpoint, ForgeHTTP, binding, check_bases, connection_client
from forge_service.provider_table import ForgeTable
from forge_service.token_auth import PresentedToken
from forge_service.user_scoped import ForgeInstance, TokenIdentity, TokenRefusedError, TokenVerifier


class TokenConnectionStateClient(Protocol):
    """The state-service RPCs a token connection is written and removed with."""

    async def upsert_forge_token_connection(
        self, upsert_forge_token_connection_request: UpsertForgeTokenConnectionRequest,
    ) -> UpsertForgeTokenConnectionResponse:
        ...

    async def delete_user_o_auth_token(
        self, delete_user_o_auth_token_request: DeleteUserOAuthTokenRequest,
    ) -> DeleteUserOAuthTokenResponse:
        ...


@dataclass(frozen=True, slots=True)
class TokenConnectorDeps:
    cipher: TokenCipher
    state_client: TokenConnectionStateClient
    #: A NO-AUTH client: the token is the request's own header, never the client's.
    http_client: ForgeHTTP | httpx.AsyncClient
    credential_resolver: ForgeCredentialResolver
    #: Which forges this build routes, and the settings that pick the edition at an instance.
    build: ForgeBuild
    #: DNS for the address check — the system's, unless a test pins one.
    resolver: Resolver | None = None


def _status(code: grpclib.const.Status, message: str) -> grpclib.GRPCError:
    return grpclib.GRPCError(code, message)


class TokenConnector:
    """Connects and disconnects pasted tokens on any user-scoped forge."""

    def __init__(self, deps: TokenConnectorDeps) -> None:
        self._deps = deps

    @property
    def forges(self) -> ForgeTable:
        """The forges this connector can check a token for."""
        return self._deps.build.forges

    async def method_of(self, provider: str, user_id: str) -> AuthMethod | None:
        """How ``user_id`` connects ``provider`` now — ``None`` when they have not."""
        credential = await self._deps.credential_resolver.get_credential(user_id, provider)
        return credential.auth_method if credential is not None else None

    async def connect(
        self, provider: str, req: ConnectWithTokenRequest,
    ) -> ForgeUserConnection:
        for value, name in ((req.user_id, "user_id"), (req.token, "token")):
            if not value:
                raise _status(grpclib.const.Status.INVALID_ARGUMENT, f"{name} is required")
        instance = _instance(provider, req.base_url)
        checked = await self._verify(provider, instance, req)
        token = await self._store(provider, req.user_id, instance, checked)
        self._deps.credential_resolver.invalidate(req.user_id, provider)
        return connection_of(provider, token, AuthMethod.PERSONAL_TOKEN)

    async def disconnect(self, provider: str, user_id: str) -> bool:
        """Forget the token; ``True`` when one was there.

        The credential row — the instance and "connected with a token" — stays, as an OAuth
        application stays when its token is dropped: Disconnect ends the connection, removing
        the credential is its own request (``DeleteForgeCredential``).
        """
        deleted = await self._deps.state_client.delete_user_o_auth_token(
            DeleteUserOAuthTokenRequest(user_id=user_id, provider=provider),
        )
        self._deps.credential_resolver.invalidate(user_id, provider)
        return deleted.deleted

    async def _verify(self, provider: str, instance: str, req: ConnectWithTokenRequest) -> _Checked:
        try:
            checked = await _ask(self._deps, provider, instance, req)
        except (OutboundUrlRefusedError, ForgeConnectionError, httpx.HTTPError) as exc:
            raise connection_rpc_error(
                exc, operation=f"{provider} token verification", refusal_status=grpclib.Status.INVALID_ARGUMENT,
            ) from None
        if not checked.identity.account_username:
            raise _status(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"{forge_provider(provider).display_name} at {instance} answered this token "
                "without naming an account — it treats it as anonymous, so it was not stored",
            )
        return checked

    async def _store(self, provider: str, user_id: str, instance: str, checked: _Checked) -> UserOAuthToken:
        identity, expires = checked.identity, checked.identity.expires_at
        response = await self._deps.state_client.upsert_forge_token_connection(
            UpsertForgeTokenConnectionRequest(
                user_id=user_id, provider=provider, base_url=instance,
                access_token_enc=self._deps.cipher.encrypt(checked.presented.token),
                expires_at=Timestamp(seconds=int(expires.timestamp())) if expires else Timestamp(),
                scopes=list(identity.scopes), account_username=identity.account_username,
                token_login=checked.presented.login, forge_binding=checked.binding,
            ),
        )
        return response.token


def _instance(provider: str, base_url: str) -> str:
    """The instance the token belongs to: the one given, or the forge's one public address."""
    spec = forge_provider(provider)
    if AuthMethod.PERSONAL_TOKEN not in spec.auth_methods:
        raise _status(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"{spec.display_name} is not connected with a pasted token "
            f"(it is connected by: {', '.join(sorted(spec.auth_methods))})",
        )
    instance = (base_url or spec.default_instance_url).rstrip("/")
    if not instance:
        raise _status(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"base_url is required — a {spec.display_name} token belongs to the instance "
            "that issued it",
        )
    return instance


def _edition_at(deps: TokenConnectorDeps, provider: str, instance: str) -> tuple[ForgeInstance, TokenVerifier]:
    """The forge at ``instance`` and its edition's token check — or the status saying why not."""
    forge = deps.build.forges.user_scoped.get(provider)
    if forge is None:
        raise _status(
            grpclib.const.Status.FAILED_PRECONDITION,
            f"this build of forge-service routes no {provider} forge, so it cannot check its token",
        )
    try:
        at = forge.at(deps.build.settings, instance)
    except ValueError:
        raise ForgeConnectionError(ForgeFailure.INVALID_ADDRESS) from None
    if at.edition.verify_token is None:
        raise _status(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"{at.edition.name} is not connected with a pasted token",
        )
    return at, at.edition.verify_token


@dataclass(frozen=True, slots=True)
class _Checked:
    """A pasted token the forge vouched for: what it said, and what will be stored."""

    identity: TokenIdentity
    presented: PresentedToken
    binding: str


def _presented(at: ForgeInstance, req: ConnectWithTokenRequest) -> PresentedToken:
    """The token as its edition presents it — with the login the edition asks for, or alone."""
    label = at.edition.token_login
    if not label:
        return PresentedToken(token=req.token)
    if not req.token_login.strip():
        raise _status(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"{at.edition.name} signs a pasted token with your {label} — give it beside the token",
        )
    return PresentedToken(token=req.token, login=req.token_login.strip())


async def _ask(
    deps: TokenConnectorDeps, provider: str, instance: str, req: ConnectWithTokenRequest,
) -> _Checked:
    at, verify = _edition_at(deps, provider, instance)
    presented = _presented(at, req)
    check_bases(at)
    for url in dict.fromkeys((at.instance_url, at.api_base_url)):
        await resolve_outbound_url(url, resolver=deps.resolver)
    target = Endpoint(at.api_base_url, "GET", at.edition.verification_paths)
    try:
        async with connection_client(deps.http_client, target) as http:
            identity = await verify(at, presented, http)
        return _Checked(identity=identity, presented=presented, binding=binding(at, req.user_id))
    except TokenRefusedError as exc:
        status = exc.status_code
        reason = ForgeFailure.TOKEN_REFUSED
        if status is not None and status >= 500:
            reason = ForgeFailure.UNAVAILABLE
        elif status is not None and status not in {401, 403}:
            reason = ForgeFailure.PROVIDER_ERROR
        raise ForgeConnectionError(reason, status_code=status) from None


def connection_of(
    provider: str, token: UserOAuthToken, method: AuthMethod | None,
) -> ForgeUserConnection:
    """A user's connection as ``ListUserForges`` and ``ConnectWithToken`` report it."""
    return ForgeUserConnection(
        provider=provider, installation_id="", repos_count=0,
        scopes=list(token.scopes), connected_at=token.created_at,
        auth_method=str(method) if method else "", account_username=token.account_username,
        token_login=token.token_login,
    )


__all__ = [
    "TokenConnectionStateClient",
    "TokenConnector",
    "TokenConnectorDeps",
    "connection_of",
]
