"""A forge a person connects with a credential of their own, made by the tests (ADR-230).

The machinery for such forges — the resolver, the token factory, the authorization-code
flow, the pasted-token connector, the table of a build — is open code: it is where a
build's extension plugs a forge in. The forges themselves are not: every one the shared
list names is in the paid build. So the open tests of that machinery drive it over this
stand-in instead of a real forge.

The stand-in answers under a name the shared list carries (``gitlab`` by default — any
listed forge connected by an authorization code would do): the name is shared data, and a
table that routes it routes the stand-in in its place. Its authorization-code flow has the
common shape — PKCE, the client authenticated in the form body, ``/oauth/authorize``,
``/oauth/token``, ``/oauth/revoke`` under the instance — so a test can answer the token
exchange at those paths. Its adapter does nothing but remember what it was built with.

What it does NOT stand for: any real forge's API. A test that needs one is a test of that
forge and lives with it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from types import MappingProxyType
from typing import Any, ClassVar, cast

import httpx
from ai_council_shared.repo_link import LinkGrammar
from forge_service.adapter import ForgeAdapter
from forge_service.config import Settings
from forge_service.connection_test import ConnectionTestResult
from forge_service.oauth_dialect import ClientAuth, OAuthDialect
from forge_service.provider_table import INSTALLATION, ForgeTable
from forge_service.token_auth import BearerRefreshAuth, UserTokenProvider
from forge_service.user_scoped import (
    ForgeEdition,
    ForgeInstance,
    InstanceProbe,
    TokenVerifier,
    UserScopedForge,
)

#: The listed name the stand-in answers under.
PROVIDER = "gitlab"

#: The scopes the stand-in's authorization-code flow asks for.
SCOPES = "read write"


class StandInAdapter:
    """An adapter that remembers the client and the token provider it was built with."""

    provider: ClassVar[str] = PROVIDER

    def __init__(self, client: httpx.AsyncClient, token_provider: UserTokenProvider) -> None:
        self._client = client
        self._token_provider = token_provider


def _adapter(client: httpx.AsyncClient, token_provider: UserTokenProvider) -> ForgeAdapter:
    # Deliberately not a ForgeAdapter: no machinery under test calls a forge operation, and a
    # test that would is a test of a real forge. The cast says so where the edition is built.
    return cast("ForgeAdapter", StandInAdapter(client, token_provider))


def _dialect(provider: str, scope: str) -> Callable[[Settings], OAuthDialect]:
    def dialect(_settings: Settings) -> OAuthDialect:
        return OAuthDialect(
            provider=provider,
            authorize_path="/oauth/authorize",
            token_path="/oauth/token",
            client_auth=ClientAuth.FORM,
            pkce=True,
            scope=scope,
            revoke_path="/oauth/revoke",
        )

    return dialect


def _api_base_url(_settings: Settings, instance_url: str) -> str:
    return instance_url


def _client(api_base_url: str, token_provider: UserTokenProvider) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=api_base_url, auth=BearerRefreshAuth(token_provider))


async def _probe(_instance: ForgeInstance, _http: httpx.AsyncClient) -> ConnectionTestResult:
    return ConnectionTestResult(ok=True)


def stand_in_edition(
    *,
    provider: str = PROVIDER,
    scope: str = SCOPES,
    verify_token: TokenVerifier | None = None,
    probe: InstanceProbe = _probe,
) -> ForgeEdition:
    """The stand-in's one edition; a test may give it its own token check and probe."""
    return ForgeEdition(
        name="Stand-in",
        dialect=_dialect(provider, scope),
        api_base_url=_api_base_url,
        auth=BearerRefreshAuth,
        client=_client,
        adapter=_adapter,
        probe=probe,
        verify_token=verify_token,
    )


#: Every segment of a pasted link's path is the repository.
LINKS = LinkGrammar(repository_segments=lambda _pasted, segments: segments)


def stand_in_forge(*, provider: str = PROVIDER, edition: ForgeEdition | None = None) -> UserScopedForge:
    """The stand-in forge under ``provider``, speaking ``edition`` (the stand-in's own by default)."""
    return UserScopedForge(
        provider=provider,
        editions=(edition or stand_in_edition(provider=provider),),
        links=LINKS,
        private_visibility="A private repository is visible only to its members.",
    )


STAND_IN = stand_in_forge()


def table_of(*forges: UserScopedForge) -> ForgeTable:
    """A build that routes ``forges`` as its user-scoped forges and the installation forge."""
    return ForgeTable(
        user_scoped=MappingProxyType({forge.provider: forge for forge in forges}),
        installation=INSTALLATION,
    )


#: A build whose one user-scoped forge is the stand-in.
STAND_IN_TABLE = table_of(STAND_IN)


def with_edition(forge: UserScopedForge, **changes: Any) -> UserScopedForge:
    """``forge`` with its one edition changed — a test's own verifier, auth or name."""
    return dataclasses.replace(forge, editions=(dataclasses.replace(forge.editions[0], **changes),))


__all__ = [
    "LINKS",
    "PROVIDER",
    "SCOPES",
    "STAND_IN",
    "STAND_IN_TABLE",
    "StandInAdapter",
    "stand_in_edition",
    "stand_in_forge",
    "table_of",
    "with_edition",
]
