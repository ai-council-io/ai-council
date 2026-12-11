"""Lazy OAuth flow provider for forge-service (T1.11.b.c, ADR-024 / P1.11).

T1.11.b.c moves the decision "is GitLab/GitHub OAuth configured?" from
boot time (``bootstrap.build_forge_deps``) to per-RPC: the servicer
asks :class:`OAuthFlowProvider` for a flow on every Connect /
Disconnect / callback call, and the provider reads the relevant
``forge.*`` keys from state-service ``system_config`` (cached upstream
by :class:`~forge_service.system_config_cache.SystemConfigReader`).

This solves the deployment gap that has kept ``forge-service`` out of
``infrastructure/docker-compose.yml`` since T1.5.f — operators no
longer need OAuth App credentials in env vars before the container
boots.  See knowledge decision
``forge-service-boot-time-config-is-a-design-dead-end-runtime-editable-required-follow-up-to-t1-5-f``
for the full context.

Flow handlers are constructed cheaply (:class:`AuthorizationCodeFlow` and
:class:`GitHubAppInstallFlow` accept their credentials as ctor args
since T1.11.b.c).  The shared ``httpx.AsyncClient`` for the token
exchanges lives on the provider so TCP/TLS pools are
amortised across calls — same shape as the
:class:`~forge_service.factory.ForgeProviderFactory` clients.

Returns ``None`` (not raise) when credentials are absent.  The
servicer translates that to ``FAILED_PRECONDITION`` per the T1.11.b
design contract; the provider stays neutral about the gRPC status
code.
"""
from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Protocol

import httpx
from ai_council_proto.ai_council.state.v1 import (
    ConsumeOAuthStateRequest,
    ConsumeOAuthStateResponse,
    CreateOAuthStateRequest,
    CreateOAuthStateResponse,
    DeleteForgeInstallationRequest,
    DeleteForgeInstallationResponse,
    DeleteUserOAuthTokenRequest,
    DeleteUserOAuthTokenResponse,
    UpsertForgeInstallationRequest,
    UpsertForgeInstallationResponse,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
)
from ai_council_shared.forge_providers import AuthMethod

from forge_service.connection_test import (
    ConnectionTestResult,
    GitHubAppInstallations,
    fetch_github_app,
    list_github_app_installations,
    probe_github,
)
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.errors import not_set_up
from forge_service.forge_build import ForgeBuild
from forge_service.oauth import (
    AuthorizationCodeFlow,
    FlowDeps,
    GitHubAppInstallFlow,
    ReposFetcher,
)
from forge_service.oauth_dialect import OAuthDialect
from forge_service.provider_table import ForgeTable
from forge_service.token_connection import (
    TokenConnectionStateClient,
    TokenConnector,
    TokenConnectorDeps,
)

logger = logging.getLogger(__name__)

#: How long the App's page, as ``GET /app`` names it, is reused for one App ID + key.
#: It changes only when the App is renamed on GitHub; ten minutes keeps a rename from
#: lingering while two installs in a row never wait on GitHub twice.
_GITHUB_APP_PAGE_TTL_S = 600.0


class _StateFlowClient(TokenConnectionStateClient, Protocol):
    """Union of the authorization-code, GitHub install and token-connection Protocols.

    Both flow handlers' narrow Protocols are subsets of ``StateServiceStub``;
    the provider's state_client must satisfy both.  Pyright checks
    structural fit at the call sites where the handler is built.
    """

    async def create_o_auth_state(
        self,
        create_o_auth_state_request: CreateOAuthStateRequest,
    ) -> CreateOAuthStateResponse:
        ...

    async def consume_o_auth_state(
        self,
        consume_o_auth_state_request: ConsumeOAuthStateRequest,
    ) -> ConsumeOAuthStateResponse:
        ...

    async def upsert_user_o_auth_token(
        self,
        upsert_user_o_auth_token_request: UpsertUserOAuthTokenRequest,
    ) -> UpsertUserOAuthTokenResponse:
        ...

    async def delete_user_o_auth_token(
        self,
        delete_user_o_auth_token_request: DeleteUserOAuthTokenRequest,
    ) -> DeleteUserOAuthTokenResponse:
        ...

    async def upsert_forge_installation(
        self,
        upsert_forge_installation_request: UpsertForgeInstallationRequest,
    ) -> UpsertForgeInstallationResponse:
        ...

    async def delete_forge_installation(
        self,
        delete_forge_installation_request: DeleteForgeInstallationRequest,
    ) -> DeleteForgeInstallationResponse:
        ...


# Async config getter, same shape used by the factory (T1.11.b.b).  In
# production this is :meth:`~forge_service.system_config_cache.SystemConfigReader.get`;
# tests inject a closure over a static dict.
SystemConfigGetter = Callable[[str], Awaitable[str | None]]


class OAuthFlowProvider:
    """Lazily construct OAuth flow handlers from ``system_config``.

    Construction:

    ``OAuthFlowProvider(build=…, cipher=…, state_client=…,
    system_config=reader.get, credential_resolver=…, repos_fetcher=fetch)``

    A single instance lives for the lifetime of the forge-service
    process, parallel to :class:`~forge_service.factory.ForgeProviderFactory`.
    Both share the same ``system_config`` getter — one upstream
    state-service fetch covers reads from both (TTL cache dedup).
    """

    def __init__(
        self,
        *,
        build: ForgeBuild,
        cipher: TokenCipher,
        state_client: _StateFlowClient,
        system_config: SystemConfigGetter,
        credential_resolver: ForgeCredentialResolver,
        repos_fetcher: ReposFetcher,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._build = build
        self._settings = build.settings
        self._cipher = cipher
        self._state = state_client
        self._sysconfig = system_config
        self._credential_resolver = credential_resolver
        self._repos_fetcher = repos_fetcher
        self._owns_http = http_client is None
        # OAuth handshakes hit the provider's TLS endpoint cold. Slow or
        # geo-distant self-hosted GitLab installations can take 20+
        # seconds to complete the first TLS handshake (live observation
        # 2026-04-25: a self-hosted GitLab's first cold connect ~18-33s). We
        # set a generous 60s connect timeout AND wire in 2 transport
        # retries so a flaky first attempt is silently re-tried with
        # exponential backoff before surfacing as a user-visible 503.
        # OAuth flows fire rarely (per user Connect / Disconnect /
        # refresh) so the worst-case 3×60s tail is acceptable; a clean
        # success on the first cold attempt remains the common path.
        self._http = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=60.0, read=30.0, write=30.0, pool=30.0),
            transport=httpx.AsyncHTTPTransport(retries=2),
        )
        # (api base, app id, key digest) -> (the App's page, monotonic expiry).
        self._github_app_pages: dict[tuple[str, str, str], tuple[str, float]] = {}
        self._closed = False

    async def get_code_flow(
        self, provider: str, user_id: str,
    ) -> AuthorizationCodeFlow | None:
        """The authorization-code flow of ``user_id``'s own application on ``provider`` (M3).

        ``None`` (not raise) when the user has no complete application registered there —
        the servicer maps it to ``FAILED_PRECONDITION``. Used by the start and disconnect
        roads, where the acting user is known up front, so the user's ``client_id`` can be
        baked into the authorize URL; the callback goes through
        :meth:`get_code_completion_flow`. A fresh handler per call, so a credential rotation
        propagates without a restart; only the shared ``httpx.AsyncClient`` is heavy.
        """
        self._ensure_open()
        # Same reason as `test_connection`: CONNECT is a click, made moments
        # after the credentials were saved, and a cached negative would refuse
        # it. Machine paths (push-credential minting, adapter builds) keep the
        # cache — the distinction is manual verification versus automated use,
        # not "important" versus "unimportant".
        self._credential_resolver.invalidate(user_id, provider)
        creds = await self._credential_resolver.get_credential(user_id, provider)
        if creds is None or creds.auth_method is not AuthMethod.OAUTH_APP:
            # A pasted token is connected through ``token_connector``; it has no application.
            return None
        return AuthorizationCodeFlow(
            provider=provider,
            dialect_at=self._dialect_at(provider),
            app=creds.app,
            deps=FlowDeps(cipher=self._cipher, state_client=self._state, http_client=self._http),
        )

    async def get_code_completion_flow(self, provider: str) -> AuthorizationCodeFlow | None:
        """The authorization-code flow for the OAuth callback on ``provider`` (M3).

        The callback carries no ``user_id`` — it is only knowable after the ``oauth_state``
        row is atomically consumed — so this flow is built WITHOUT an application, and the
        resolver is threaded in to resolve the consumer's after consuming the state.

        Always returns a flow: "is this forge configured?" is only answerable per user, and
        the user is not known until the one-time state has been consumed.
        ``complete_flow`` therefore consumes first and answers "not configured for this
        user" afterwards (→ ``FAILED_PRECONDITION``), keeping replay protection intact.
        """
        self._ensure_open()
        return AuthorizationCodeFlow(
            provider=provider,
            dialect_at=self._dialect_at(provider),
            app=None,
            deps=FlowDeps(
                cipher=self._cipher, state_client=self._state, http_client=self._http,
                credential_resolver=self._credential_resolver,
            ),
        )

    @property
    def forges(self) -> ForgeTable:
        """The forges this build routes."""
        return self._build.forges

    def token_connector(self) -> TokenConnector:
        """The road of a pasted token on any user-scoped forge (ADR-213), over this
        provider's state client, cipher, no-auth HTTP pool and credential cache."""
        self._ensure_open()
        return TokenConnector(TokenConnectorDeps(
            cipher=self._cipher, state_client=self._state, http_client=self._http,
            credential_resolver=self._credential_resolver, build=self._build,
        ))

    def requested_scopes(self, provider: str, instance_url: str) -> str:
        """The ``scope`` the authorize redirect of ``provider`` sends at ``instance_url`` — read
        off the dialect the flow itself is built with, so what the settings card shows and
        what the forge is asked for are one value."""
        return self._dialect_at(provider)(instance_url).scope

    def _dialect_at(self, provider: str) -> Callable[[str], OAuthDialect]:
        """The OAuth dialect of ``provider`` at an instance, under this deployment's settings."""
        return lambda instance_url: self._build.user_forge_at(provider, instance_url).dialect

    async def get_github_flow(self) -> GitHubAppInstallFlow | None:
        """Build a :class:`GitHubAppInstallFlow` from current ``system_config``.

        ``None`` when the App ID or its private key is missing — the pair a
        GitHub App IS to Council. Its slug and page are GitHub's to name
        (``GET /app``) and are read only when an install starts, so the status
        probe and the install callback never wait on GitHub. Constructs a fresh
        handler each call.
        """
        self._ensure_open()
        try:
            app_id, private_key_pem = await self._read_github_app()
        except OSError as exc:
            logger.warning(
                "GitHub App private key file %s is unreadable; GitHub is reported "
                "as not configured: %s",
                self._settings.github_app_private_key_path, exc,
            )
            return None
        if not app_id or not private_key_pem:
            return None
        return GitHubAppInstallFlow(
            app_page=partial(self._github_app_page, app_id, private_key_pem),
            state_client=self._state,
            repos_fetcher=self._repos_fetcher,
        )

    async def _read_github_app(self) -> tuple[str, str]:
        """``(app_id, private_key_pem)`` — ``""`` for whichever is not configured.

        The key is the inline ``system_config`` PEM or, failing that, the file at
        ``github_app_private_key_path`` — the order
        ``ForgeProviderFactory._read_github_private_key`` mints tokens with.
        Raises ``OSError`` when the configured key file cannot be read.
        """
        app_id = await self._sysconfig("forge.github.app_id") or ""
        private_key_pem = await self._sysconfig("forge.github.app_private_key_pem") or ""
        if not private_key_pem and self._settings.github_app_private_key_path:
            private_key_pem = Path(
                self._settings.github_app_private_key_path,
            ).read_text(encoding="utf-8")
        return app_id, private_key_pem

    async def _github_app_page(self, app_id: str, private_key_pem: str) -> str:
        """The App's page as GitHub names it, reused for one App ID + key.

        Raises :class:`~forge_service.connection_test.GitHubAppRefusedError` (the
        servicer answers FAILED_PRECONDITION with its sentence) or lets
        ``httpx.HTTPError`` through (UNAVAILABLE). Nothing is cached on failure.
        """
        api_base_url = self._settings.github_api_base_url
        key = (
            api_base_url,
            app_id,
            hashlib.sha256(private_key_pem.encode("utf-8")).hexdigest(),
        )
        now = time.monotonic()
        cached = self._github_app_pages.get(key)
        if cached is not None and cached[1] > now:
            return cached[0]
        app = await fetch_github_app(
            app_id=app_id,
            private_key_pem=private_key_pem,
            api_base_url=api_base_url,
            http=self._http,
        )
        self._github_app_pages[key] = (app.html_url, now + _GITHUB_APP_PAGE_TTL_S)
        return app.html_url

    async def list_github_installations(self) -> GitHubAppInstallations | None:
        """The App's installations as GitHub lists them (ADR-172); ``None`` when not configured.

        Reads the App ID and key exactly as the install road does (``_read_github_app``, on the
        fresh reader), so an admin looking at the list right after saving the App is not
        answered from a cache. An unreadable key file is a ``RuntimeError`` with the reason —
        the servicer answers it FAILED_PRECONDITION, as it answers the install road.
        """
        self._ensure_open()
        try:
            app_id, private_key_pem = await self._read_github_app()
        except OSError as exc:
            raise RuntimeError(f"GitHub App private key file is unreadable ({exc}).") from exc
        if not app_id or not private_key_pem:
            return None
        return await list_github_app_installations(
            app_id=app_id,
            private_key_pem=private_key_pem,
            api_base_url=self._settings.github_api_base_url,
            http=self._http,
        )

    async def test_connection(
        self, user_id: str, provider: str,
    ) -> ConnectionTestResult:
        """Dry-run validate ``provider``'s configured credentials (T1.11.c.iii).

        A user-scoped forge's credentials are per user (M3); an installation forge's are
        the deployment's, and ``user_id`` is ignored. Not configured is an inline
        ``ok=False`` *result*, not an error, so the UI renders it next to Save. A
        state-service read failure propagates as the underlying ``GRPCError`` (the servicer
        maps it to ``UNAVAILABLE``); it is never masked as ``ok=true``.

        The shared ``_http`` pool (no-auth, generous cold-TLS connect timeout + transport
        retries) backs every probe; a dedicated pool would buy nothing.
        """
        self._ensure_open()
        if provider in self._build.forges.user_scoped:
            return await self._test_user_scoped(user_id, provider)
        if provider in self._build.forges.installation:
            return await self._test_github_app()
        return ConnectionTestResult(
            ok=False, error_message=f"Unknown provider: {provider!r}",
        )

    async def _test_user_scoped(self, user_id: str, provider: str) -> ConnectionTestResult:
        # A user pressing TEST is asking about the state right now, so this path must
        # not be answered from a cache the user's own write has already invalidated. The
        # resolver caches NEGATIVES for 60 s, and the settings page fills that cache on
        # load (`providers/status` resolves), so "open page, save credentials, press
        # test" reliably reported "not configured" for up to a minute (reported from the
        # live install 2026-08-24).
        self._credential_resolver.invalidate(user_id, provider)
        creds = await self._credential_resolver.get_credential(user_id, provider)
        if creds is None:
            return ConnectionTestResult(ok=False, error_message=not_set_up(provider))
        instance = self._build.user_forge_at(provider, creds.base_url)
        return await instance.edition.probe(instance, self._http)

    async def _test_github_app(self) -> ConnectionTestResult:
        # The same read the install road makes (`get_github_flow`), so the test
        # validates the key the live provider would use.
        try:
            app_id, pem = await self._read_github_app()
        except OSError as exc:
            return ConnectionTestResult(
                ok=False,
                error_message=f"GitHub private key file is unreadable ({exc}).",
            )
        if not app_id or not pem:
            return ConnectionTestResult(
                ok=False,
                error_message=(
                    "GitHub is not configured — set app_id and the private "
                    "key (PEM) first."
                ),
            )
        return await probe_github(
            app_id=app_id,
            private_key_pem=pem,
            api_base_url=self._settings.github_api_base_url,
            http=self._http,
        )

    async def close(self) -> None:
        """Idempotent shutdown: release the httpx pool we own."""
        if self._closed:
            return
        self._closed = True
        if self._owns_http:
            await self._http.aclose()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("OAuthFlowProvider is closed")
