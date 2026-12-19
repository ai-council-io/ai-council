"""User-scoped flows share only network pools. GitHub App has a separate operator-configured client."""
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
from ai_council_shared.outbound_url import OutboundUrlRefusedError

from forge_service.connection_diagnostics import probe_failure_message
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
from forge_service.forge_http import Endpoint, ForgeHTTP, check_bases, connection_client
from forge_service.oauth import (
    AuthorizationCodeFlow,
    FlowDeps,
    GitHubAppInstallFlow,
    ReposFetcher,
)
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
        self._http = http_client or ForgeHTTP()
        self._github_http = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=60.0), transport=httpx.AsyncHTTPTransport(retries=2),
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
        :meth:`get_code_completion_flow`. Each handler gets fresh credentials.
        The provider owns the shared transport pools.
        """
        self._ensure_open()
        creds = await self._credential_resolver.fresh(user_id, provider)
        if creds is None or creds.auth_method is not AuthMethod.OAUTH_APP:
            # A pasted token is connected through ``token_connector``; it has no application.
            return None
        return AuthorizationCodeFlow(
            provider=provider,
            instance_at=partial(self._build.user_forge_at, provider),
            app=creds.app,
            deps=FlowDeps(
                cipher=self._cipher, state_client=self._state, http_client=self._http,
                credential_resolver=self._credential_resolver,
            ),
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
            instance_at=partial(self._build.user_forge_at, provider),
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
        return self._build.user_forge_at(provider, instance_url).dialect.scope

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
            http=self._github_http,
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
            http=self._github_http,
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
        creds = await self._credential_resolver.fresh(user_id, provider)
        if creds is None:
            return ConnectionTestResult(ok=False, error_message=not_set_up(provider))
        try:
            instance = self._build.user_forge_at(provider, creds.base_url)
            check_bases(instance)
            target = Endpoint(instance.api_base_url, "GET", (instance.edition.probe_path,))
            async with connection_client(self._http, target) as http:
                return await instance.edition.probe(instance, http)
        except (OutboundUrlRefusedError, httpx.HTTPError) as exc:
            return ConnectionTestResult(
                ok=False, error_message=probe_failure_message(exc, operation=f"{provider} API probe"),
            )
        except ValueError:
            return ConnectionTestResult(ok=False, error_message="Invalid forge web or API address")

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
            http=self._github_http,
        )

    async def close(self) -> None:
        """Idempotent shutdown: release the httpx pool we own."""
        if self._closed:
            return
        self._closed = True
        if self._owns_http:
            await self._http.aclose()
            await self._github_http.aclose()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("OAuthFlowProvider is closed")
