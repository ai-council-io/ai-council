"""Installation-token provider + GitHub App httpx auth flow (T1.4, ADR-024).

Why an installation token is not a refresh token:

* A GitHub App authenticates itself to GitHub via a short-lived JWT
  signed with the app's RSA private key.  That JWT is then exchanged at
  ``POST /app/installations/{id}/access_tokens`` for an **installation
  access token** (IAT) valid for ~1 hour across the repositories the
  installation was granted.
* There is no refresh token: to extend access beyond the ~1h window you
  simply mint a new JWT + exchange for a new IAT.  The production
  :class:`InstallationTokenProvider` implementation (lands with T1.5)
  will cache tokens until a few seconds before expiry and re-mint as
  needed.

:class:`GitHubAppAuth` mirrors :class:`~forge_service.token_auth.BearerRefreshAuth`
in shape — 401→refresh-once-then-propagate — so the two adapters share
the same failure semantics despite the different underlying auth model.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx

from forge_service.adapter import PushToken


@dataclass(frozen=True, slots=True)
class InstallationToken:
    """Short-lived installation access token minted by the App.

    ``expires_at`` is GitHub's advertised expiry (populated from the
    API response).  Providers MAY refresh earlier for safety margin;
    the adapter never inspects this field directly — it only reads
    ``token`` to stamp ``Authorization``.
    """

    token: str
    expires_at: datetime


class InstallationTokenProvider(Protocol):
    """Supplier of installation access tokens for a single GitHub App installation.

    ``get_installation_token`` MUST return a currently-valid cached IAT
    when available, otherwise mint a new one.  The adapter never sees
    the App's RSA private key; the JWT-signing + exchange flow is the
    provider's concern.

    ``refresh_installation_token`` MUST force a re-mint (invalidating
    any cached IAT).  Called by :class:`GitHubAppAuth` when a request
    unexpectedly returns 401 — the cached IAT may have been revoked
    from the GitHub side (uninstall, permission change).

    ``mint_push_token`` mints a token for ``git push`` — callers may
    narrow scope to a single repository by passing ``repo`` (e.g.
    ``"acme/alpha"``).  Unlike the API-use IAT, this token may have
    tighter repo scope via the ``repositories`` body field on
    ``POST /app/installations/{id}/access_tokens``.  Impl may return
    the same IAT as ``get_installation_token`` if repo-scoping isn't
    used at deployment time.
    """

    async def get_installation_token(self) -> InstallationToken:
        """Return a cached-or-freshly-minted installation token."""
        ...

    async def refresh_installation_token(self) -> InstallationToken:
        """Force-mint a fresh token and return it.

        Invalidates the provider's cache.  Safe to call concurrently;
        concurrent callers observe the same fresh token.
        """
        ...

    async def mint_push_token(self, repo: str | None = None) -> PushToken:
        """Mint a short-lived push token, optionally narrowed to one repo.

        ``repo`` is the ``owner/repo`` slug.  ``None`` means "same scope
        as the installation itself" (useful when repo-narrowing isn't
        needed — e.g., dev environments).  The production impl posts to
        ``/app/installations/{id}/access_tokens`` with
        ``{"repositories": [repo]}`` when ``repo`` is set, leaving it
        unset otherwise.
        """
        ...


class GitHubAppAuth(httpx.Auth):
    """httpx auth flow that stamps Bearer + GitHub required headers.

    GitHub's REST v3 requires:

    * ``Authorization: Bearer <installation_access_token>``
    * ``Accept: application/vnd.github+json``
    * ``X-GitHub-Api-Version: 2022-11-28``

    The last two pin the API version and keep responses stable against
    silent GitHub schema evolution.  The auth flow stamps them on every
    request (even retries), so the adapter never has to remember.

    401 → invalidate cached IAT, re-mint, retry once.  A second 401
    propagates to the caller: a freshly-minted token that's still
    rejected means the installation was uninstalled or the App was
    disabled — looping would mask the real failure.
    """

    # See GitLabAuth — polling workflows stream large bodies, don't buffer.
    requires_response_body = False

    _ACCEPT = "application/vnd.github+json"
    _API_VERSION = "2022-11-28"

    def __init__(self, token_provider: InstallationTokenProvider) -> None:
        self._token_provider = token_provider

    async def async_auth_flow(
        self,
        request: httpx.Request,
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        self._stamp_headers(
            request,
            (await self._token_provider.get_installation_token()).token,
        )
        response = yield request

        if response.status_code != 401:
            return

        refreshed = await self._token_provider.refresh_installation_token()
        self._stamp_headers(request, refreshed.token)
        yield request

    @classmethod
    def _stamp_headers(cls, request: httpx.Request, token: str) -> None:
        request.headers["Authorization"] = f"Bearer {token}"
        request.headers["Accept"] = cls._ACCEPT
        request.headers["X-GitHub-Api-Version"] = cls._API_VERSION
