"""A user's token, and the httpx auth flow that carries it (ADR-024, ADR-213).

Every forge a person connects with a credential of their own — GitLab, Bitbucket — talks
to its API the same way: ``Authorization: Bearer <token>``, and on a 401 one refresh and
one retry. This module holds that contract and nothing provider-specific; how a token is
refreshed (which endpoint, how the client authenticates there) is the token provider's.

:class:`BearerRefreshAuth` deliberately retries at most once: if the second attempt still
returns 401 the credentials are invalid, and bubbling the 401 lets the caller surface the
problem to the person. A token that cannot be refreshed at all (a pasted personal token)
answers ``refresh_access_token`` by raising — the 401 then carries that sentence instead.

The GitHub App model is not here: an installation token is minted from the App's key, not
refreshed, and has its own provider (:mod:`forge_service.github.auth`).
"""
from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from typing import Protocol

import httpx
from ai_council_shared.forge_providers import AuthMethod

from forge_service.adapter import PushToken

__all__ = ["BearerRefreshAuth", "PresentedToken", "TokenProvider", "UserTokenProvider"]


class TokenProvider(Protocol):
    """Supplier of access tokens for one user on one forge instance.

    ``get_access_token`` MUST return the currently-valid cached token when one is
    available; the adapter never sees refresh tokens. ``refresh_access_token`` MUST be
    concurrency-safe (one in-process lock per user and forge — ADR-024 §3: a rotating
    refresh token used twice logs the user out) and MUST persist the rotated pair
    before returning.
    """

    async def get_access_token(self) -> str:
        """Return the cached access token; propagate a storage failure."""
        ...

    async def refresh_access_token(self, rejected_token: str | None = None, /) -> str:
        """Return a fresh token, exchanging it if the stored one was rejected or expires soon."""
        ...

    async def mint_push_token(self) -> PushToken:
        """A token with enough life left for a clone or a push, and its expiry.

        Must NOT force an exchange: a forge that revokes the previous access token on
        every rotation would otherwise have concurrent consumers revoke each other's
        credentials mid-operation (the 2026-07-09 incident).
        """
        ...


class UserTokenProvider(TokenProvider, Protocol):
    """A :class:`TokenProvider` for one user on the instance they connected (ADR-213).

    An OAuth token the forge refreshes, or a token the person pasted — the resolver builds
    the adapter's client over :attr:`base_url` and checks a repository's host against it.
    """

    @property
    def base_url(self) -> str:
        """The instance, without a trailing slash."""
        ...

    @property
    def auth_method(self) -> AuthMethod:
        """How the person connected — a forge may push the two under different git names."""
        ...

    async def presented_token(self) -> PresentedToken:
        """The token as a request presents it: with the login, where the forge wants one."""
        ...


@dataclass(frozen=True, slots=True)
class PresentedToken:
    """What a request carries: the token, and the login it goes with when the forge wants one.

    ``login`` is empty for a token presented alone (OAuth, a Bitbucket Data Center HTTP access
    token); Bitbucket Cloud signs an API token as HTTP Basic with the Atlassian account email.
    """

    token: str
    login: str = ""


def _unauthorized(response: httpx.Response) -> bool:
    return response.status_code == 401  # noqa: PLR2004 — Unauthorized


class BearerRefreshAuth(httpx.Auth):
    """httpx auth flow that injects ``Authorization`` and refreshes once on 401.

    httpx's auth contract yields the prepared request, receives the response, and may
    yield more requests before returning. On a 401 we ask the provider to refresh,
    re-stamp the header, and yield the same request once more. A second 401 is the
    caller's — further retries would mask a real credential failure.

    ``is_stale`` decides which answers mean "the token is no longer good". By default every
    401 does. A forge that also answers 401 to a valid token lacking a permission passes its
    own: Bitbucket Data Center does, and there a refresh would rotate a healthy OAuth token —
    or, for a pasted token, tell the person to paste a new one — for a question their account
    may simply not ask.
    """

    # Don't hold the full body in memory while deciding whether to retry — a 401 is
    # small, but a response in general can be a multi-megabyte page of notes.
    requires_response_body = False

    def __init__(
        self,
        token_provider: TokenProvider,
        is_stale: Callable[[httpx.Response], bool] | None = None,
    ) -> None:
        self._token_provider = token_provider
        self._is_stale = is_stale or _unauthorized

    async def async_auth_flow(
        self,
        request: httpx.Request,
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        token = await self._token_provider.get_access_token()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request

        if not self._is_stale(response):
            return

        refreshed = await self._token_provider.refresh_access_token(token)
        request.headers["Authorization"] = f"Bearer {refreshed}"
        yield request
