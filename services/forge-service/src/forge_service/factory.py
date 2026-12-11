"""Provider factory for forge-service (T1.5.e.iii + T1.11.b.b, ADR-024).

Owns the lifecycle of token providers + the shared resources they need:

* **Per-user, per-forge asyncio.Lock** for the forges a person connects with
  their own credential (GitLab, Bitbucket) — every provider built for a
  given user on a given forge shares the same lock so the cross-refresh race
  protection (ADR-024 §3) works even when multiple coroutines inside the
  process each call ``refresh_access_token`` concurrently.
* **Per-installation asyncio.Lock AND provider instance** for GitHub —
  in addition to lock sharing, we share the provider itself because the
  IAT cache lives inside the instance.  Two callers that ask the
  factory for "the provider for installation 12345" get the same object
  and benefit from each other's cached IAT.
* **Shared httpx clients** — one for the user-scoped forges' OAuth token
  exchange (no-auth, used by :class:`RefreshingOAuthTokenProvider`) and one for GitHub
  installation-token mint (no-auth, used by
  :class:`GitHubInstallationTokenProvider`).  Shared pools amortise
  TCP/TLS setup across all callers.

T1.11.b.b: provider credentials are no longer pulled from boot-time
``Settings``.  GitHub App id / private-key PEM come from an injected
:data:`SystemConfigGetter` (deployment-global system_config).  A user-scoped
forge's credentials are **per-user** (M3): ``client_id`` / ``client_secret`` /
``base_url`` resolve through an injected :class:`ForgeCredentialResolver` keyed on
``(provider, user_id)``.
Both layers cache upstream to keep state-service load bounded.  Missing
credentials surface as ``RuntimeError("provider not configured")``; the
servicer converts that to ``FAILED_PRECONDITION``.

``close()`` is lifecycle-safe: idempotent, closes both httpx clients
and clears caches.

The factory is **constructed once** in forge-service ``main.py`` and
handed to the gRPC servicer (T1.5.e.iv / T1.5.e.v).  Do not instantiate
per request.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
from ai_council_proto.ai_council.state.v1 import (
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
)
from ai_council_shared.forge_providers import AuthMethod

from forge_service.credential_resolver import ForgeCredentialResolver, UserForgeCredential
from forge_service.crypto import TokenCipher
from forge_service.errors import not_set_up
from forge_service.forge_build import ForgeBuild
from forge_service.github.provider import GitHubInstallationTokenProvider
from forge_service.pasted_token import PastedTokenProvider
from forge_service.provider_table import ForgeTable
from forge_service.refreshing_token import RefreshingOAuthTokenProvider, TokenStore
from forge_service.token_auth import UserTokenProvider
from forge_service.user_scoped import ForgeInstance


class _StateTokensClient(Protocol):
    """Narrow subset of ``StateServiceStub`` shared by both providers."""

    async def get_user_o_auth_token(
        self,
        get_user_o_auth_token_request: GetUserOAuthTokenRequest,
    ) -> GetUserOAuthTokenResponse:
        ...

    async def upsert_user_o_auth_token(
        self,
        upsert_user_o_auth_token_request: UpsertUserOAuthTokenRequest,
    ) -> UpsertUserOAuthTokenResponse:
        ...


# Async config getter keyed on namespaced ``forge.*`` names.  Production
# wiring points this at :class:`~forge_service.system_config_cache.SystemConfigReader`.
SystemConfigGetter = Callable[[str], Awaitable[str | None]]


@dataclass(frozen=True, slots=True)
class _GitHubCreds:
    """Resolved GitHub App credentials.

    ``private_key_pem`` is whichever of (1) ``forge.github.app_private_key_pem``
    in system_config or (2) the file at ``settings.github_app_private_key_path``
    is present, in that order.  System_config wins when both are set.
    """

    app_id: str
    private_key_pem: str


class ForgeProviderFactory:
    """Constructs and caches token providers for both forge families."""

    def __init__(
        self,
        *,
        build: ForgeBuild,
        cipher: TokenCipher,
        state_client: _StateTokensClient,
        system_config: SystemConfigGetter,
        credential_resolver: ForgeCredentialResolver,
        user_forge_http_client: httpx.AsyncClient | None = None,
        github_http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Wire dependencies.

        ``system_config`` reads runtime-editable GitHub App credentials
        from state-service (T1.11.a) via a TTL cache (T1.11.b.a).
        ``credential_resolver`` resolves a user's own OAuth application on a
        user-scoped forge — ``client_id`` / ``client_secret`` / ``base_url`` —
        keyed on ``(provider, user_id)`` (M3).

        HTTP clients may be injected (for tests with ``MockTransport``)
        or left as ``None`` to let the factory construct them from
        ``build.settings``.  The factory then owns their lifecycle and closes
        them in :meth:`close`.
        """
        self._build = build
        self._cipher = cipher
        self._state = state_client
        self._system_config = system_config
        self._credential_resolver = credential_resolver
        # Track which clients we own vs. borrow — only close owned ones.
        self._owns_user_forge_http = user_forge_http_client is None
        self._owns_github_http = github_http_client is None
        # These clients carry the token-refresh + push-credential API calls
        # (an adapter's get_push_credential → provider token refresh). They hit
        # the SAME self-hosted forge over the SAME flaky link as the OAuth-flow
        # client (flow_provider), so they get the SAME resilience: a generous
        # cold-connect timeout + transport-level retries. Without the retries a
        # single stale-pool / cold-connect blip surfaces as UNAVAILABLE and a
        # workspace task abandons before it ever reaches ``git clone`` (observed
        # 2026-06-05: GetPushCredential ConnectTimeout to a self-hosted GitLab while MR
        # polling on the same host succeeded). 2 retries with httpx's built-in
        # exponential backoff; rare-enough calls that the worst-case tail is fine.
        self._user_forge_http = user_forge_http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=60.0, read=30.0, write=30.0, pool=30.0),
            transport=httpx.AsyncHTTPTransport(retries=2),
        )
        self._github_http = github_http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=60.0, read=30.0, write=30.0, pool=30.0),
            transport=httpx.AsyncHTTPTransport(retries=2),
        )

        # Per-(provider, user) refresh locks.  Provider instances are cheap
        # to construct, so we cache only the locks (shared across
        # provider rebuilds); the token provider itself is rebuilt on
        # each call and reads fresh state from state-service.
        self._user_locks: dict[tuple[str, str], asyncio.Lock] = {}

        # Per-installation GitHub mint locks + provider instances.
        # The IAT cache lives in the provider, so sharing the instance
        # is the whole point.
        self._github_locks: dict[str, asyncio.Lock] = {}
        self._github_providers: dict[str, GitHubInstallationTokenProvider] = {}

        self._closed = False

    # ------------------------------------------------------------------
    # User-scoped forges (GitLab, Bitbucket)
    # ------------------------------------------------------------------

    async def user_token_provider(
        self, provider: str, user_id: str,
    ) -> UserTokenProvider:
        """Build the token provider for ``user_id`` on the user-scoped forge ``provider``.

        How the user connected decides which (ADR-213): their own OAuth application gets a
        token refreshed under a lock shared by every provider built for the same user and
        forge; a pasted token is used as given. The credential resolves through the resolver
        (cached upstream); an unconfigured user → :class:`RuntimeError` naming what to set.
        """
        self._ensure_open()
        creds = await self._read_user_creds(provider, user_id)
        store = TokenStore(
            state_client=self._state, cipher=self._cipher, http_client=self._user_forge_http,
        )
        if creds.auth_method is AuthMethod.PERSONAL_TOKEN:
            return PastedTokenProvider(
                user_id=user_id, provider=provider, instance_url=creds.base_url, store=store,
            )
        return RefreshingOAuthTokenProvider(
            user_id=user_id,
            app=creds.app,
            dialect=self.user_forge_at(provider, creds.base_url).dialect,
            store=store,
            refresh_lock=self._user_locks.setdefault((provider, user_id), asyncio.Lock()),
        )

    @property
    def forges(self) -> ForgeTable:
        """The forges this build routes — the resolver reads them here."""
        return self._build.forges

    def user_forge_at(self, provider: str, instance_url: str) -> ForgeInstance:
        """The user-scoped forge ``provider`` at ``instance_url``: the edition that answers
        there under this deployment's settings, and the addresses it is reached at."""
        return self._build.user_forge_at(provider, instance_url)

    def connection_generation(self, provider: str, user_id: str) -> int:
        """Bumped by every connect of ``user_id`` on ``provider``: an adapter built at another
        generation may hold a token provider of the wrong kind and is rebuilt."""
        return self._credential_resolver.generation(user_id, provider)

    # ------------------------------------------------------------------
    # GitHub
    # ------------------------------------------------------------------

    async def github_installation_token_provider(
        self,
        installation_id: str,
    ) -> GitHubInstallationTokenProvider:
        """Return the cached (or freshly-built) IAT provider for an installation.

        Repeat callers for the same ``installation_id`` observe the
        same provider instance, which means they share the in-process
        IAT cache — saving JWT-signing + mint round-trips.

        The cached instance is returned regardless of whether
        ``system_config`` credentials have rotated since it was built;
        rotation propagates on the next :meth:`close` / re-init cycle
        rather than mid-call (see knowledge note for T1.11.b.b).
        """
        self._ensure_open()
        cached = self._github_providers.get(installation_id)
        if cached is not None:
            return cached

        creds = await self._read_github_creds()
        lock = self._github_locks.setdefault(installation_id, asyncio.Lock())
        provider = GitHubInstallationTokenProvider(
            app_id=creds.app_id,
            installation_id=installation_id,
            private_key_pem=creds.private_key_pem,
            base_url=self._build.settings.github_api_base_url,
            http_client=self._github_http,
            mint_lock=lock,
        )
        self._github_providers[installation_id] = provider
        return provider

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def close(self) -> None:
        """Idempotently release resources.

        Closes the HTTP clients we own (leaves injected ones alone —
        callers own those) and drops the caches.  Safe to call twice.
        """
        if self._closed:
            return
        self._closed = True
        if self._owns_user_forge_http:
            await self._user_forge_http.aclose()
        if self._owns_github_http:
            await self._github_http.aclose()
        self._user_locks.clear()
        self._github_locks.clear()
        self._github_providers.clear()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("ForgeProviderFactory is closed")

    async def _read_user_creds(self, provider: str, user_id: str) -> UserForgeCredential:
        creds = await self._credential_resolver.get_credential(user_id, provider)
        if creds is None:
            raise RuntimeError(not_set_up(provider))
        return creds

    async def _read_github_creds(self) -> _GitHubCreds:
        app_id = await self._system_config("forge.github.app_id")
        if not app_id:
            raise RuntimeError(
                "GitHub App is not configured — an admin must set "
                "forge.github.app_id under Settings > Git Forges",
            )
        private_key_pem = await self._read_github_private_key()
        return _GitHubCreds(app_id=app_id, private_key_pem=private_key_pem)

    async def _read_github_private_key(self) -> str:
        """Resolve the App private key from system_config or file fallback.

        ``system_config`` PEM wins over the Settings-level
        ``github_app_private_key_path`` so an admin UI rotation
        supersedes the operator's mounted file without touching disk.
        """
        inline = await self._system_config("forge.github.app_private_key_pem")
        if inline:
            return inline
        path_str = self._build.settings.github_app_private_key_path
        if path_str:
            return Path(path_str).read_text(encoding="utf-8")
        raise RuntimeError(
            "GitHub App private key is not configured — set either "
            "forge.github.app_private_key_pem under Settings > Git Forges "
            "or AI_COUNCIL_GITHUB_APP_PRIVATE_KEY_PATH env var (file path)",
        )
