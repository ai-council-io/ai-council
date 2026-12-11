"""A token the person pasted — used as it was given until the forge refuses it (ADR-213).

The :class:`~forge_service.token_auth.TokenProvider` for a forge connected with a pasted token
(a Bitbucket Cloud API token, a Bitbucket Data Center HTTP access token) instead of an OAuth
application of the person's own. Nothing can be refreshed: no refresh token was issued and no
application exists to exchange one with. So the forge refusing the token (the Bearer auth's one
retry on 401 calls :meth:`refresh_access_token`) and an expiry that has passed both end in
:class:`~forge_service.errors.ForgeReauthRequiredError` asking for a new token, which the UI
shows as "reconnect".

What it does NOT do: check the token. That happens once, when the person pastes it
(:mod:`forge_service.token_connection`), with the request the working path makes first.
"""
from __future__ import annotations

from datetime import UTC, datetime

from ai_council_proto.ai_council.state.v1 import GetUserOAuthTokenRequest
from ai_council_proto.ai_council.state.v1 import UserOAuthToken as ProtoUserOAuthToken
from ai_council_shared.forge_providers import AuthMethod, forge_provider

from forge_service.adapter import PushToken
from forge_service.errors import ForgeReauthRequiredError
from forge_service.refreshing_token import TokenStore
from forge_service.token_auth import PresentedToken


class PastedTokenProvider:
    """State-service-backed provider of one user's pasted token on one forge instance."""

    def __init__(
        self, *, user_id: str, provider: str, instance_url: str, store: TokenStore,
    ) -> None:
        if not user_id:
            raise ValueError("user_id is required")
        if not instance_url:
            raise ValueError("instance_url is required")
        self._user_id = user_id
        self._provider = provider
        self._instance_url = instance_url.rstrip("/")
        self._store = store

    @property
    def base_url(self) -> str:
        """The instance the token was issued by, without a trailing slash."""
        return self._instance_url

    @property
    def auth_method(self) -> AuthMethod:
        return AuthMethod.PERSONAL_TOKEN

    async def get_access_token(self) -> str:
        return self._store.cipher.decrypt((await self._row()).access_token_enc)

    async def presented_token(self) -> PresentedToken:
        """The token and the login it was pasted with — one read of the row for both."""
        row = await self._row()
        return PresentedToken(token=self._store.cipher.decrypt(row.access_token_enc), login=row.token_login)

    async def refresh_access_token(self) -> str:
        """Called after the forge answered 401: the token is dead, and only the person can
        give a new one."""
        raise self._reconnect(
            "refused the token you pasted — it expired or was revoked; "
            "paste a new one in Settings → Git Forges",
        )

    async def mint_push_token(self) -> PushToken:
        row = await self._row()
        return PushToken(
            token=self._store.cipher.decrypt(row.access_token_enc), expires_at=_expiry(row),
        )

    async def _row(self) -> ProtoUserOAuthToken:
        response = await self._store.state_client.get_user_o_auth_token(
            GetUserOAuthTokenRequest(user_id=self._user_id, provider=self._provider),
        )
        if not response.found:
            raise self._reconnect("has no token on file — paste one in Settings → Git Forges")
        expires = _expiry(response.token)
        if expires is not None and expires <= datetime.now(UTC):
            raise self._reconnect(
                f"token you pasted expired on {expires:%Y-%m-%d} — "
                "paste a new one in Settings → Git Forges",
            )
        return response.token

    def _reconnect(self, what: str) -> ForgeReauthRequiredError:
        name = forge_provider(self._provider).display_name
        return ForgeReauthRequiredError(provider=self._provider, message=f"{name} {what}")


def _expiry(row: ProtoUserOAuthToken) -> datetime | None:
    """When the token expires — ``None`` when the forge did not say."""
    if row.expires_at is None or row.expires_at.seconds <= 0:
        return None
    return datetime.fromtimestamp(row.expires_at.seconds, tz=UTC)


__all__ = ["PastedTokenProvider"]
