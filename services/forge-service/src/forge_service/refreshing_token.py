"""A user's OAuth token that refreshes itself, on any forge that rotates it (ADR-024, ADR-213).

The :class:`~forge_service.token_auth.TokenProvider` for a person who connected through
an OAuth application of their own. Owns the refresh exchange, the ciphertext↔plaintext
boundary and the per-user lock that protects the rotating-refresh race of ADR-024 §3.
GitLab and both Bitbucket editions rotate the refresh token on every use, so one
implementation serves all three; the forge's endpoint and client authentication come from
its :class:`~forge_service.oauth_dialect.OAuthDialect`.

* ``get_access_token`` — reads state-service once and returns the decrypted cached token
  if still valid; otherwise refreshes.
* ``refresh_access_token`` — takes the per-user lock, re-reads the row (another coroutine
  may have refreshed while this one waited), exchanges the refresh token, upserts the
  rotated pair.
* ``mint_push_token`` — reuses the stored token while it has ``_PUSH_TOKEN_MIN_TTL`` of
  life left, and otherwise refreshes under the same lock. It must NOT force an exchange: a
  forge that revokes the previous access token on every rotation would have concurrent
  consumers (two analyses, a sweep, a VM-agent ``git push``) revoke each other.

What it does NOT do: hold a token the person pasted. Such a token cannot be refreshed;
asking it to is answered by its own provider with a sentence about pasting a new one.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

import httpx
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
)
from ai_council_shared.forge_providers import AuthMethod

from forge_service.adapter import PushToken
from forge_service.crypto import TokenCipher
from forge_service.errors import ForgeReauthRequiredError
from forge_service.oauth_dialect import (
    AppCredentials,
    OAuthDialect,
    parse_token_response,
    post_token_request,
)
from forge_service.token_auth import PresentedToken

if TYPE_CHECKING:
    from ai_council_proto.ai_council.state.v1 import UserOAuthToken as ProtoUserOAuthToken


# Refresh this long before the advertised expiry, so a token about to die mid-request is
# never handed out. Access tokens here live one to two hours.
_REFRESH_BUFFER = timedelta(seconds=60)

# Lifetime a token must still have for ``mint_push_token`` to hand it out unchanged. git
# needs the credential at connection setup and at the final transfer, not continuously, so
# 20 minutes outlives any realistic clone/push. Refreshing ABOVE it would rotate the token
# and revoke it for every other consumer (the 2026-07-09 incident: 27 analyses of one
# project, each minting, each killing its predecessor's token → every clone failed with
# ``HTTP Basic: Access denied``).
_PUSH_TOKEN_MIN_TTL = timedelta(minutes=20)


class _StateTokensClient(Protocol):
    """The two state-service RPCs a token provider uses."""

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


@dataclass(frozen=True, slots=True)
class TokenStore:
    """Where a user's token row lives, how it is sealed, and the client the exchange uses.

    ``http_client`` must be a NO-AUTH client: the token endpoint authenticates the
    application, not the user, so the adapter's Bearer-wrapped client cannot be reused.
    """

    state_client: _StateTokensClient
    cipher: TokenCipher
    http_client: httpx.AsyncClient


class RefreshingOAuthTokenProvider:
    """State-service-backed token provider for one user on one forge instance.

    ``refresh_lock`` is caller-owned so a factory can share one lock across every
    provider built for the same user and forge.
    """

    def __init__(
        self,
        *,
        user_id: str,
        app: AppCredentials,
        dialect: OAuthDialect,
        store: TokenStore,
        refresh_lock: asyncio.Lock,
    ) -> None:
        if not user_id:
            raise ValueError("user_id is required")
        if not app.instance_url:
            raise ValueError("instance_url is required")
        self._user_id = user_id
        self._app = AppCredentials(
            client_id=app.client_id,
            client_secret=app.client_secret,
            instance_url=app.instance_url.rstrip("/"),
        )
        self._dialect = dialect
        self._store = store
        self._lock = refresh_lock

    @property
    def base_url(self) -> str:
        """The instance this user's application belongs to, without a trailing slash.

        The resolver builds the adapter's client over it and checks a repository's host
        against it, so a re-registration against another instance propagates on the next
        provider build.
        """
        return self._app.instance_url

    @property
    def auth_method(self) -> AuthMethod:
        return AuthMethod.OAUTH_APP

    async def presented_token(self) -> PresentedToken:
        """An OAuth access token is presented alone."""
        return PresentedToken(token=await self.get_access_token())

    async def get_access_token(self) -> str:
        """A valid plaintext access token, refreshed when near expiry."""
        row = await self._fetch_row_or_raise()
        if _is_token_fresh(row.expires_at):
            return self._store.cipher.decrypt(row.access_token_enc)
        return await self.refresh_access_token()

    async def refresh_access_token(self) -> str:
        """Rotate the pair through the forge's token endpoint and persist it."""
        token_bundle = await self._refresh_under_lock()
        return token_bundle.access_token

    async def mint_push_token(self) -> PushToken:
        """A token with at least ``_PUSH_TOKEN_MIN_TTL`` of life left.

        The fast path hands the cached token back untouched — no exchange, so no rotation,
        so no revocation of the token every OTHER consumer is using. Only below the
        threshold does one lock-serialised exchange happen; everyone waiting on that lock
        then re-reads the row and reuses the winner's token.
        """
        row = await self._fetch_row_or_raise()
        if _is_token_fresh(row.expires_at, buffer=_PUSH_TOKEN_MIN_TTL):
            return PushToken(
                token=self._store.cipher.decrypt(row.access_token_enc),
                expires_at=_timestamp_to_datetime(row.expires_at),
            )
        bundle = await self._refresh_under_lock(min_ttl=_PUSH_TOKEN_MIN_TTL)
        return PushToken(token=bundle.access_token, expires_at=bundle.expires_at)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @property
    def _forge(self) -> str:
        return self._dialect.display_name

    async def _fetch_row_or_raise(self) -> ProtoUserOAuthToken:
        response = await self._store.state_client.get_user_o_auth_token(
            GetUserOAuthTokenRequest(user_id=self._user_id, provider=self._dialect.provider),
        )
        if not response.found:
            # No connection at all — only the interactive Connect fixes this, so it is a
            # re-auth condition (the UI shows "connect"), not a generic error.
            raise ForgeReauthRequiredError(
                provider=self._dialect.provider,
                message=(
                    f"no {self._forge} connection on file — connect your {self._forge} "
                    "account in Settings → Git Forges"
                ),
            )
        return response.token

    async def _refresh_under_lock(
        self, *, min_ttl: timedelta = _REFRESH_BUFFER,
    ) -> _RefreshResult:
        """Take the lock, re-check freshness against ``min_ttl``, exchange if still needed.

        Callers pass their own threshold so that coroutines queued on the lock collapse
        onto the winner's token instead of each burning a rotation.
        """
        async with self._lock:
            row = await self._fetch_row_or_raise()
            if _is_token_fresh(row.expires_at, buffer=min_ttl):
                return _RefreshResult(
                    access_token=self._store.cipher.decrypt(row.access_token_enc),
                    expires_at=_timestamp_to_datetime(row.expires_at),
                )
            if not row.refresh_token_enc:
                raise ForgeReauthRequiredError(
                    provider=self._dialect.provider,
                    message=(
                        f"stored {self._forge} connection has no refresh token — "
                        f"reconnect your {self._forge} account in Settings → Git Forges"
                    ),
                )
            refresh_plain = self._store.cipher.decrypt(row.refresh_token_enc)
            exchange = await self._exchange_refresh_token(refresh_plain)
            await self._persist_new_tokens(exchange, row.scopes)
            return exchange

    async def _exchange_refresh_token(self, refresh_token: str) -> _RefreshResult:
        """POST ``grant_type=refresh_token`` to the forge's token endpoint and parse it."""
        response = await post_token_request(
            self._store.http_client, self._dialect, self._app,
            {"grant_type": "refresh_token", "refresh_token": refresh_token},
        )
        if response.status_code >= 400:  # noqa: PLR2004
            raise self._refusal(response)
        exchange = parse_token_response(response.json())
        return _RefreshResult(
            access_token=exchange.access_token,
            refresh_token=exchange.refresh_token,
            expires_at=exchange.expires_at,
        )

    def _refusal(self, response: httpx.Response) -> Exception:
        """What a refused refresh means for the person.

        ``invalid_grant`` — the refresh token expired, was revoked or was rotated away — is
        NOT self-recoverable: only an interactive Connect mints a new one, so it is
        re-auth-required and the UI shows "reconnect". ``invalid_client`` — the application's
        secret was regenerated or expired — needs the person too: the current pair saved,
        then a Connect; the dialect names where the forge shows it. Anything else is an
        upstream or operator error and keeps the forge's words.
        """
        body = response.text[:200]
        refused = response.status_code in (400, 401)
        if refused and "invalid_grant" in body:
            return self._reconnect(
                f"{self._forge} refresh token expired or was revoked — "
                f"reconnect your {self._forge} account in Settings → Git Forges",
            )
        if refused and "invalid_client" in body:
            hint = f" {self._dialect.client_refused_hint}" if self._dialect.client_refused_hint else ""
            return self._reconnect(
                f"{self._forge} refused this OAuth application's client id or secret.{hint} "
                "Save the current pair in Settings → Git Forges and connect again",
            )
        return RuntimeError(
            f"{self._forge} {self._dialect.token_path} refresh failed "
            f"(HTTP {response.status_code}): {body}",
        )

    def _reconnect(self, message: str) -> ForgeReauthRequiredError:
        return ForgeReauthRequiredError(provider=self._dialect.provider, message=message)

    async def _persist_new_tokens(self, refresh: _RefreshResult, scopes: list[str]) -> None:
        """Encrypt and upsert the rotated token pair."""
        if refresh.refresh_token is None:
            raise RuntimeError(
                "internal: _persist_new_tokens called with no new refresh token",
            )
        await self._store.state_client.upsert_user_o_auth_token(
            UpsertUserOAuthTokenRequest(
                user_id=self._user_id,
                provider=self._dialect.provider,
                access_token_enc=self._store.cipher.encrypt(refresh.access_token),
                refresh_token_enc=self._store.cipher.encrypt(refresh.refresh_token),
                expires_at=Timestamp(seconds=int(refresh.expires_at.timestamp())),
                scopes=list(scopes),
            ),
        )


class _RefreshResult:
    """A successful exchange — ``refresh_token`` is ``None`` on the "already refreshed by
    another coroutine" path, which reuses the stored access token and reveals no refresh token.
    """

    __slots__ = ("access_token", "expires_at", "refresh_token")

    def __init__(
        self,
        *,
        access_token: str,
        expires_at: datetime,
        refresh_token: str | None = None,
    ) -> None:
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.expires_at = expires_at


def _is_token_fresh(
    expires_at_ts: Timestamp | None,
    buffer: timedelta = _REFRESH_BUFFER,
) -> bool:
    """True if the token has at least ``buffer`` lifetime left."""
    if expires_at_ts is None or expires_at_ts.seconds <= 0:
        # No advertised expiry — treat as "needs refresh" to be safe.
        return False
    expires_at = datetime.fromtimestamp(expires_at_ts.seconds, tz=UTC)
    return expires_at > datetime.now(UTC) + buffer


def _timestamp_to_datetime(ts: Timestamp | None) -> datetime:
    if ts is None or ts.seconds <= 0:
        return datetime.now(UTC)
    return datetime.fromtimestamp(ts.seconds, tz=UTC)


__all__ = ["RefreshingOAuthTokenProvider", "TokenStore"]
