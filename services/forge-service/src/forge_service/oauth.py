"""OAuth flow handlers for forge-service (T1.5.e.iv, ADR-024, ADR-213).

Two flow families live side-by-side:

* :class:`AuthorizationCodeFlow` — OAuth2 Authorization Code (+ PKCE where the forge
  takes it) for every forge a person connects with their own application: GitLab,
  Bitbucket. Exchanges ``code`` at the forge's token endpoint for access + refresh tokens
  and persists them to ``user_oauth_token``; the forge's spelling of the flow is its
  :class:`~forge_service.oauth_dialect.OAuthDialect`.
* :class:`GitHubAppInstallFlow` — GitHub App installation flow
  (T1.5.e.iv.b).  Redirects to the App's own page (as ``GET /app`` names
  it) plus ``/installations/new``, with a CSRF ``state`` nonce; on callback
  consumes the nonce, fetches the
  installation's repo list via an injected repos-fetcher, and persists
  a ``forge_installation`` row.  There is no token exchange — later
  calls mint installation tokens via
  :class:`~forge_service.github.provider.GitHubInstallationTokenProvider`.

Three operations per flow:

* ``start_flow`` — generate CSRF state (+ PKCE verifier), persist, return the
  authorize URL browsers redirect to.
* ``complete_flow`` — consume state, exchange ``code`` (+ ``code_verifier``) for
  tokens, encrypt, upsert to ``user_oauth_token``.
* ``disconnect`` — revoke at the forge (best-effort, where it has an endpoint)
  then delete the ``user_oauth_token`` row.

The handlers keep all persistent state in state-service.

``next_url`` is **not persisted yet** (T1.5.f will decide whether to
carry it via api-gateway cookie, extend the oauth_state table with a
column, or pack it into the state nonce).  The ``next_url`` parameter
on :meth:`start_flow` is accepted but ignored at this layer for now;
:meth:`complete_flow` returns an empty ``next_url`` placeholder.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import grpclib
import httpx
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ConsumeOAuthStateRequest,
    ConsumeOAuthStateResponse,
    CreateOAuthStateRequest,
    CreateOAuthStateResponse,
    DeleteForgeInstallationRequest,
    DeleteForgeInstallationResponse,
    DeleteUserOAuthTokenRequest,
    DeleteUserOAuthTokenResponse,
    OAuthState,
    UpsertForgeInstallationRequest,
    UpsertForgeInstallationResponse,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
)
from ai_council_shared.forge_errors import ForgeFailure
from ai_council_shared.forge_providers import forge_provider
from ai_council_shared.outbound_url import OutboundUrlRefusedError

from forge_service.connection_diagnostics import ForgeConnectionError, oauth_token_refusal, private_forge_request
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.forge_http import Endpoint, ForgeHTTP, binding, check_bases, check_connection, connection_client
from forge_service.oauth_dialect import (
    AppCredentials,
    OAuthDialect,
    TokenExchange,
    post_token_request,
    token_exchange,
)
from forge_service.user_scoped import ForgeInstance

logger = logging.getLogger(__name__)


# Number of bytes of entropy for the OAuth state nonce.  32 bytes of
# CSPRNG output renders as ~43 URL-safe chars; GitLab accepts 128-char
# states so we're well under the cap.
_STATE_ENTROPY_BYTES = 32

# PKCE verifier length per RFC 7636 §4.1: [43, 128] characters.
# 64 bytes of entropy → 86 characters, comfortable middle ground.
_PKCE_VERIFIER_ENTROPY_BYTES = 64


class _StateFlowClient(Protocol):
    """Narrow subset of ``StateServiceStub`` the flow handler talks to."""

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


@dataclass(frozen=True, slots=True)
class StartFlowResult:
    """Return of a flow's ``start_flow``."""

    authorize_url: str
    state: str


@dataclass(frozen=True, slots=True)
class CompleteFlowResult:
    """Return of a flow's ``complete_flow``."""

    user_id: str
    # Empty placeholder until T1.5.f decides where next_url lives.
    next_url: str


@dataclass(frozen=True, slots=True)
class FlowDeps:
    """What a flow handler writes through and talks over — shared by every forge's flow.

    """

    cipher: TokenCipher
    state_client: _StateFlowClient
    http_client: ForgeHTTP | httpx.AsyncClient
    credential_resolver: ForgeCredentialResolver | None = None


class AuthorizationCodeFlow:
    """One forge's OAuth 2.0 authorization-code flow (GitLab, Bitbucket).

    Stateless: one instance per call is cheap; concurrency safety comes from the
    state-service atomic ``consume_oauth_state`` RPC and the ``upsert_user_oauth_token``
    path. What differs between forges — endpoints, PKCE, ``scope``, how the client
    authenticates at the token endpoint — is the :class:`OAuthDialect`'s.

    The dialect is chosen per INSTANCE (``instance_at``), not per flow: one forge may speak
    another dialect on another instance (Bitbucket Cloud and Data Center), and on the
    callback the instance is known only once the state names the user and their
    application is read.

    The OAuth ``redirect_uri`` is NOT held here: the api-gateway derives it once from its
    public origin (``ui_base_url``) and passes the SAME value on both legs, so the
    authorize and token-exchange values match.
    """

    def __init__(
        self,
        *,
        provider: str,
        instance_at: Callable[[str], ForgeInstance],
        app: AppCredentials | None,
        deps: FlowDeps,
    ) -> None:
        """``app`` is the user's application on the start and disconnect roads.

        ``None`` is the NORMAL callback construction: the application is resolved per user
        after the one-time state is consumed, from ``deps.credential_resolver`` — guarding
        it here would reintroduce a deployment-wide gate for a value that is per user.
        """
        incomplete = app is not None and not (
            app.client_id and app.client_secret and app.instance_url
        )
        if incomplete or (app is None and deps.credential_resolver is None):
            raise RuntimeError(
                f"{forge_provider(provider).display_name} OAuth App is not configured — "
                "register your own "
                "application, with the instance it belongs to, under "
                "Settings > Git Forges (ADR-041: client_id, client_secret and "
                "base_url are per user, not deployment-wide)",
            )
        self._provider = provider
        self._name = forge_provider(provider).display_name
        self._instance_at = instance_at
        self._app = app
        self._deps = deps

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def start_flow(
        self,
        user_id: str,
        next_url: str,  # noqa: ARG002 — T1.5.f will route this
        redirect_uri: str,
    ) -> StartFlowResult:
        """Generate state (+ PKCE where the forge takes it), persist, return the authorize URL."""
        if not redirect_uri:
            raise ValueError("redirect_uri is required")
        app = self._require_app()
        if not app.revision:
            raise RuntimeError("Missing forge application revision — check the state service")
        at = self._instance_at(app.instance_url)
        await check_connection(at)
        dialect = at.dialect
        nonce = secrets.token_urlsafe(_STATE_ENTROPY_BYTES)
        state = _bound_state(nonce, app.revision, binding(at, user_id, app.client_id))
        verifier = secrets.token_urlsafe(_PKCE_VERIFIER_ENTROPY_BYTES) if dialect.pkce else ""
        await self._deps.state_client.create_o_auth_state(
            CreateOAuthStateRequest(
                state=state,
                user_id=user_id,
                provider=self._provider,
                pkce_verifier=verifier,
            ),
        )
        return StartFlowResult(
            authorize_url=_authorize_url(app, dialect, state, verifier, redirect_uri),
            state=state,
        )

    async def complete_flow(
        self,
        state: str,
        code: str,
        redirect_uri: str,
    ) -> CompleteFlowResult:
        """Consume state, exchange the code for tokens, persist the encrypted pair.

        M3 ordering (per-user creds): the ``oauth_state`` row is consumed FIRST —
        atomically, exactly once, so replay protection is intact and an unknown/replayed
        state fails with the opaque "unknown or already consumed" error before any
        credential lookup. Only then is the consumer's application resolved for
        ``row.user_id``. A user with none fails with a ``RuntimeError``
        (→ ``FAILED_PRECONDITION``) — the state is already consumed, which is correct: it
        is single use regardless of whether the exchange can proceed.
        """
        # Validated before consuming the one-time state so a missing input fails fast
        # without burning the nonce.
        for value, name in ((state, "state"), (code, "code"), (redirect_uri, "redirect_uri")):
            if not value:
                raise ValueError(f"{name} is required")
        row = await self._consume(state)
        app = await self._exchange_app(row.user_id)
        at = self._instance_at(app.instance_url)
        identity = binding(at, row.user_id, app.client_id)
        if not app.revision or state != _bound_state(state.partition(".")[0], app.revision, identity):
            raise ForgeConnectionError(ForgeFailure.REAUTH)
        await check_connection(at)
        exchange = await self._exchange_code(code, row.pkce_verifier, app, redirect_uri, at.dialect)
        await self._store_exchange(row, app, identity, exchange)
        return CompleteFlowResult(user_id=row.user_id, next_url="")

    async def _store_exchange(
        self, row: OAuthState, app: AppCredentials, identity: str, exchange: TokenExchange,
    ) -> None:
        request = UpsertUserOAuthTokenRequest(
            user_id=row.user_id, provider=self._provider,
            access_token_enc=self._deps.cipher.encrypt(exchange.access_token),
            refresh_token_enc=self._deps.cipher.encrypt(exchange.refresh_token),
            expires_at=Timestamp(seconds=int(exchange.expires_at.timestamp())),
            scopes=exchange.scopes, expected_forge_revision=app.revision, forge_binding=identity,
        )
        try:
            await self._deps.state_client.upsert_user_o_auth_token(request)
        except grpclib.GRPCError as error:
            if error.status is grpclib.Status.FAILED_PRECONDITION:
                raise ForgeConnectionError(ForgeFailure.REAUTH) from None
            raise

    async def disconnect(self, user_id: str) -> bool:
        """Best-effort revoke at the forge, then delete the stored row.

        Revocation failure is logged but does not abort the deletion — the user-facing
        "disconnect" guarantee is "Council no longer has your tokens"; revoking at the
        forge is hygiene, not a hard requirement.
        """
        await self._best_effort_revoke(user_id)
        resp = await self._deps.state_client.delete_user_o_auth_token(
            DeleteUserOAuthTokenRequest(user_id=user_id, provider=self._provider),
        )
        if self._deps.credential_resolver:
            self._deps.credential_resolver.invalidate(user_id, self._provider)
        return resp.deleted

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_app(self) -> AppCredentials:
        if self._app is None:
            msg = "internal: this flow was built for the callback and has no application"
            raise RuntimeError(msg)
        return self._app

    async def _consume(self, state: str) -> OAuthState:
        consume_resp = await self._deps.state_client.consume_o_auth_state(
            ConsumeOAuthStateRequest(state=state),
        )
        row = consume_resp.state_row
        if not consume_resp.found or row.provider != self._provider:
            raise ForgeConnectionError(ForgeFailure.STATE_INVALID)
        return row

    async def _exchange_app(self, user_id: str) -> AppCredentials:
        """The application the code is exchanged with — resolved for ``user_id`` on the callback."""
        resolver = self._deps.credential_resolver
        if resolver is None:
            return self._require_app()
        creds = await resolver.fresh(user_id, self._provider)
        if creds is None:
            raise ForgeConnectionError(ForgeFailure.REAUTH)
        return creds.app

    async def _exchange_code(
        self, code: str, verifier: str, app: AppCredentials, redirect_uri: str, dialect: OAuthDialect,
    ) -> TokenExchange:
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        if verifier:
            form["code_verifier"] = verifier
        response = await post_token_request(self._deps.http_client, dialect, app, form)
        if not response.is_success:
            raise oauth_token_refusal(response)
        return token_exchange(response)

    async def _best_effort_revoke(self, user_id: str) -> None:
        """POST the forge's revocation endpoint, if it has one — failure is logged, not raised.

        Revokes nothing specific: naming a token would mean reading and decrypting the row
        first, and the guarantee disconnect makes is the local delete.
        """
        app = self._app
        if app is None:
            return
        try:
            # Leave time for the local delete even on a stalled DNS lookup or TLS handshake.
            async with asyncio.timeout(5):
                at = self._instance_at(app.instance_url)
                if not at.dialect.revoke_path:
                    return
                check_bases(at)
                target = Endpoint(at.instance_url, "POST", (at.dialect.revoke_path,))
                with private_forge_request():
                    async with connection_client(self._deps.http_client, target) as http:
                        response = await http.post(
                            at.dialect.revoke_url(at.instance_url),
                            data={"client_id": app.client_id, "client_secret": app.client_secret},
                        )
                if not response.is_success:
                    logger.warning("%s revoke returned HTTP %d for user %s", self._name, response.status_code, user_id)
        except (OutboundUrlRefusedError, httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
            logger.warning("%s revoke failed for user %s (%s)", self._name, user_id, type(exc).__name__)


def _bound_state(nonce: str, revision: str, identity: str) -> str:
    """The entire value is the stored single-use key. A changed suffix cannot consume it."""
    digest = hashlib.sha256(f"{nonce}:{revision}:{identity}".encode()).hexdigest()
    return f"{nonce}.{digest}"


def _authorize_url(
    app: AppCredentials, dialect: OAuthDialect, state: str, verifier: str, redirect_uri: str,
) -> str:
    params = {
        "client_id": app.client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "state": state,
    }
    if dialect.scope:
        params["scope"] = dialect.scope
    if verifier:
        params["code_challenge"] = _pkce_s256_challenge(verifier)
        params["code_challenge_method"] = "S256"
    return f"{dialect.authorize_url(app.instance_url)}?{urlencode(params)}"


# --------------------------------------------------------------------------- #
# Parsers + helpers                                                           #
# --------------------------------------------------------------------------- #


def _pkce_s256_challenge(verifier: str) -> str:
    """Compute the RFC 7636 §4.2 S256 code challenge from a verifier.

    ``SHA256(verifier)`` → base64url-encoded without padding.
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# --------------------------------------------------------------------------- #
# GitHub App installation flow (T1.5.e.iv.b.2)                                #
# --------------------------------------------------------------------------- #


class _GitHubInstallStateClient(Protocol):
    """Narrow subset of ``StateServiceStub`` the GitHub install flow uses.

    Shares ``create_o_auth_state`` / ``consume_o_auth_state`` with the
    authorization-code flow (CSRF nonce storage) and adds the ``forge_installation``
    upsert + delete RPCs (T1.5.e.iv.b.1) for installation persistence.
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


# Async callable that fetches the repo list for an installation as a
# serialised JSON string.  The production wiring (T1.5.e.vi) composes
# ``ForgeProviderFactory.github_installation_token_provider`` with the
# GitHub adapter's ``list_repos`` and JSON-encodes the result.  Here
# the flow handler doesn't own HTTP to GitHub — tests inject fakes.
ReposFetcher = Callable[[str], Awaitable[str]]


#: The page GitHub says the App lives on — ``html_url`` of ``GET /app`` — read
#: when an install starts. A callable, not a value: it costs a request to GitHub,
#: and only the install button needs it (status and callback do not).
AppPage = Callable[[], Awaitable[str]]


class GitHubAppInstallFlow:
    """GitHub App installation flow handler.

    Responsibilities:

    * **start_flow**: read the App's page from GitHub, generate a CSRF state
      nonce, persist it (with ``pkce_verifier=""`` — GitHub App install doesn't
      use PKCE), and return ``<app page>/installations/new?state=...`` for the
      browser redirect. The page is GitHub's own answer, so the link is right on
      github.com (``/apps/<slug>``) and on Enterprise Server
      (``/github-apps/<slug>``) alike, and nobody types a slug.
    * **complete_flow**: atomically consume the state nonce, confirm it
      belongs to the GitHub provider, fetch the installation's repo list
      via the injected :data:`ReposFetcher`, and upsert a
      ``forge_installation`` row.  Returns the original ``user_id`` so
      api-gateway can cross-check against the session cookie.
    * **disconnect**: delete a ``forge_installation`` row by
      ``(provider, installation_id)``.  GitHub Apps have no revoke
      endpoint for installations — the user uninstalls the App at
      ``github.com/settings/installations`` if they want full
      server-side revocation.  Local delete is sufficient for the
      "Council no longer has access" guarantee because subsequent
      installation-token mints would fail without a stored row.
    """

    _PROVIDER = "github"

    def __init__(
        self,
        *,
        app_page: AppPage,
        state_client: _GitHubInstallStateClient,
        repos_fetcher: ReposFetcher,
    ) -> None:
        """Construct a GitHub App install flow handler.

        ``app_page`` answers the App's page as GitHub names it; the
        :class:`~forge_service.flow_provider.OAuthFlowProvider` builds it from
        the App ID and private key in ``system_config``.
        """
        self._app_page = app_page
        self._state = state_client
        self._fetch_repos = repos_fetcher

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def start_flow(
        self,
        user_id: str,
        next_url: str,  # noqa: ARG002 — T1.5.f will route this
    ) -> StartFlowResult:
        """Read the App's page, generate CSRF state, persist, return the install URL."""
        # Before the state row: a refusal (bad key, rejected credentials) must
        # not strand a nonce nobody will redeem.
        app_page = await self._app_page()
        state = secrets.token_urlsafe(_STATE_ENTROPY_BYTES)
        await self._state.create_o_auth_state(
            CreateOAuthStateRequest(
                state=state,
                user_id=user_id,
                provider=self._PROVIDER,
                # Empty verifier — the consume path uses this as a
                # signal that the row belongs to GitHub (no PKCE).
                pkce_verifier="",
            ),
        )
        params = urlencode({"state": state})
        authorize_url = f"{app_page.rstrip('/')}/installations/new?{params}"
        return StartFlowResult(authorize_url=authorize_url, state=state)

    async def complete_flow(
        self,
        state: str,
        installation_id: str,
    ) -> CompleteFlowResult:
        """Consume state, fetch repos, upsert ``forge_installation``."""
        if not state:
            raise ValueError("state is required")
        if not installation_id:
            raise ValueError("installation_id is required")

        consume_resp = await self._state.consume_o_auth_state(
            ConsumeOAuthStateRequest(state=state),
        )
        row = consume_resp.state_row
        if not consume_resp.found or row.provider != self._PROVIDER:
            raise ForgeConnectionError(ForgeFailure.STATE_INVALID)

        # Fetch repos BEFORE upserting — if the repos endpoint is down
        # we don't want a ``forge_installation`` row with empty
        # ``repos_json`` that silently masks a broken install.
        repos_json = await self._fetch_repos(installation_id)

        await self._state.upsert_forge_installation(
            UpsertForgeInstallationRequest(
                user_id=row.user_id,
                provider=self._PROVIDER,
                installation_id=installation_id,
                repos_json=repos_json,
            ),
        )
        return CompleteFlowResult(user_id=row.user_id, next_url="")

    async def disconnect(self, installation_id: str) -> bool:
        """Delete the ``forge_installation`` row.

        GitHub App installations don't have a server-side revoke
        endpoint, so disconnect is purely local.  Returns the
        ``deleted`` bool from state-service (``False`` on second call
        or when the user wasn't connected).
        """
        if not installation_id:
            raise ValueError("installation_id is required")
        resp = await self._state.delete_forge_installation(
            DeleteForgeInstallationRequest(
                provider=self._PROVIDER,
                installation_id=installation_id,
            ),
        )
        return resp.deleted
