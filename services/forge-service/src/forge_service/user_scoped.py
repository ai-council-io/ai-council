"""A forge a person connects with a credential of their own (ADR-213).

GitLab and Bitbucket are reached the same way — the user's own OAuth application on the
instance that issued it, or a token they pasted, carried by a Bearer-authenticated REST
client — and differ only in the pieces a :class:`ForgeEdition` names: the OAuth dialect,
where the REST API answers, which paths and authorization it uses, how
the instance is probed for Test connection and how a pasted token is checked.

One forge may speak several EDITIONS under one name. Bitbucket is the case: the cloud at
``bitbucket.org`` and a Data Center a company runs are one provider to a person — one
connection, one card — and two different APIs to forge-service. Which edition answers is
decided by the instance's address (:meth:`UserScopedForge.at`), never stored, so a user who
moves their credential to another instance moves edition with it.

The resolver, the token factory, the flow provider and the token connector read one of
these and contain no forge's name; adding such a forge is a new descriptor and one row in
:mod:`forge_service.provider_table`.

What this does NOT describe: a forge reached through App installations (GitHub). Its
credential is the deployment's, not the user's, and it has a road of its own.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import httpx
from ai_council_shared.repo_link import LinkGrammar

from forge_service.adapter import ForgeAdapter
from forge_service.api_client import ForgeAPIClient
from forge_service.config import Settings
from forge_service.connection_test import ConnectionTestResult
from forge_service.oauth_dialect import OAuthDialect
from forge_service.token_auth import PresentedToken, UserTokenProvider


class TokenRefusedError(Exception):
    """A pasted token could not be verified. Carry the status independently of the message."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class TokenIdentity:
    """What the forge said about a pasted token when it was checked.

    ``account_username`` is the account the forge named — empty when it answered without
    naming one, which the connector refuses: a token the forge treats as anonymous is no
    connection at all.
    """

    account_username: str
    scopes: tuple[str, ...] = ()
    #: ``None`` when the forge does not say when the token expires.
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ForgeInstance:
    """A user-scoped forge at one instance: the edition that answers there, and its addresses."""

    edition: ForgeEdition
    #: The instance as the user registered it, without a trailing slash.
    instance_url: str
    #: Where that instance's REST API answers — the client's base URL.
    api_base_url: str
    #: The edition's authorization-code flow, as the deployment's settings choose it.
    dialect: OAuthDialect


#: Checks a pasted token at an instance: ``(instance, token, http) -> identity``, the token
#: presented as the edition presents it. Asks the same question the working path asks first;
#: raises :class:`TokenRefusedError` with the forge's answer, and lets ``httpx.HTTPError``
#: through for a forge that did not answer.
TokenVerifier = Callable[[ForgeInstance, PresentedToken, httpx.AsyncClient], Awaitable[TokenIdentity]]

#: Test connection's dry run: is this a reachable instance of the edition? Never raises.
InstanceProbe = Callable[[ForgeInstance, httpx.AsyncClient], Awaitable[ConnectionTestResult]]


@dataclass(frozen=True, slots=True)
class ForgeEdition:
    """Everything provider-specific about one API a user-scoped forge speaks, and nothing else."""

    #: The edition as its vendor names it — "GitLab", "Bitbucket Data Center".
    name: str
    #: The edition's authorization-code flow; the deployment's settings may choose its scopes.
    dialect: Callable[[Settings], OAuthDialect]
    #: Where the REST API answers, from the instance URL the user registered.
    api_base_url: Callable[[Settings, str], str]
    auth: Callable[[UserTokenProvider], httpx.Auth]
    #: Allowed API roots relative to the configured API base.
    api_paths: tuple[str, ...]
    #: The :class:`ForgeAdapter` speaking it.
    adapter: Callable[[httpx.AsyncClient, UserTokenProvider], ForgeAdapter]
    probe: InstanceProbe
    probe_path: str = ""
    verification_paths: tuple[str, ...] = ()
    #: How a pasted token is checked — ``None`` for an edition nobody may connect with one.
    verify_token: TokenVerifier | None = None
    #: What the edition calls the login a pasted token is signed with, in its own words —
    #: ``""`` when a token is presented alone. Asked for on Connect; stored with the token.
    token_login: str = ""
    #: Editions with a single configured web base must match it, including port and path.
    fixed_web_url: str = ""

    def client(self, api_base_url: str, token_provider: UserTokenProvider) -> httpx.AsyncClient:
        return ForgeAPIClient(api_base_url, self.api_paths, self.auth(token_provider))


@dataclass(frozen=True, slots=True)
class UserScopedForge:
    """One user-scoped forge: its key, the editions it speaks, and how one is chosen."""

    provider: str
    editions: tuple[ForgeEdition, ...]
    #: Where the repository part of a link to this forge ends — how ``ResolveRepo`` reads a
    #: pasted address. Every edition of one forge is read by one grammar.
    links: LinkGrammar
    #: Which of ``editions`` answers at an instance URL; ``None`` for a forge with one edition.
    #: Raises ``RuntimeError`` naming the instance when none of them can.
    edition_of: Callable[[Settings, str], ForgeEdition] | None = None
    #: Why a repository that exists can still be invisible to a connection, in this forge's
    #: terms — the end of the NOT_FOUND sentence for a repository named by link.
    private_visibility: str = ""

    def at(self, settings: Settings, instance_url: str) -> ForgeInstance:
        """This forge at ``instance_url``: the edition that answers there, and its addresses."""
        instance = instance_url.rstrip("/")
        edition = self.editions[0] if self.edition_of is None else self.edition_of(settings, instance)
        return ForgeInstance(
            edition=edition,
            instance_url=instance,
            api_base_url=edition.api_base_url(settings, instance),
            dialect=edition.dialect(settings),
        )


__all__ = [
    "ForgeEdition",
    "ForgeInstance",
    "InstanceProbe",
    "TokenIdentity",
    "TokenRefusedError",
    "TokenVerifier",
    "UserScopedForge",
]
