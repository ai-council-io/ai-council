"""Production :class:`GitHubInstallationTokenProvider` (T1.5.d, ADR-024).

Authenticates as a GitHub App, exchanges a short-lived JWT for an
installation access token (IAT), caches the IAT per-installation until
near expiry, and re-mints as needed.  Optionally narrows IAT scope to
a single repository at mint time (ADR-024 §4 — principle of least
privilege for push credentials).

One instance per GitHub App installation.  The per-installation mutex
(``mint_lock``) is caller-owned so a T1.5.e factory can share one lock
across providers that target the same installation concurrently.

Why JWT + IAT exchange (and not plain OAuth like GitLab):

* GitHub Apps authenticate themselves with a JWT signed by the App's
  RSA private key (``iss=app_id``, ``iat``, ``exp`` — max 10 min TTL).
* That JWT is exchanged at ``POST /app/installations/{id}/access_tokens``
  for an IAT scoped to the installation.  Response body optionally
  accepts ``{"repositories": [name]}`` to narrow the IAT to a single
  repo — useful for push credentials where we want minimal blast
  radius.
* IATs live ~1 hour and have **no refresh-token flow** — re-minting is
  free (just sign another JWT) so the provider caches the latest IAT
  in memory rather than persisting it.  State-service does not store
  IATs — they're ephemeral and installation-scoped.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt

from forge_service.adapter import PushToken
from forge_service.github.auth import InstallationToken

# GitHub imposes a hard cap of 10 minutes on App JWTs.  Use 9 to leave
# room for clock skew between this process and GitHub's auth servers.
_APP_JWT_TTL = timedelta(minutes=9)

# Re-mint the cached IAT when it has less than this lifetime remaining.
# 60 seconds matches GitLab's buffer (T1.5.c) and is generous — GitHub
# IATs default to 3600s so refreshing 1 minute early costs <2% overhead.
_REFRESH_BUFFER = timedelta(seconds=60)


#: GitHub's answer when a narrowed mint names a repository the installation does not hold.
_UNREACHABLE_REPOSITORY = 422


class _MintRefusedError(RuntimeError):
    """GitHub refused to mint; ``status_code`` says how. Still a ``RuntimeError``, the
    uniform refusal the servicer answers FAILED_PRECONDITION with its sentence."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class GitHubInstallationTokenProvider:
    """State-less (cache-only) installation-token provider for one App installation.

    Cache is an in-process ``InstallationToken | None``; concurrent
    mints are serialised by ``mint_lock`` to avoid both burning
    quota and racing cache writes.
    """

    def __init__(
        self,
        *,
        app_id: str,
        installation_id: str,
        private_key_pem: str,
        base_url: str,
        http_client: httpx.AsyncClient,
        mint_lock: asyncio.Lock,
    ) -> None:
        if not app_id:
            raise ValueError("app_id is required")
        if not installation_id:
            raise ValueError("installation_id is required")
        if not private_key_pem:
            raise ValueError("private_key_pem is required")
        if not base_url:
            raise ValueError("base_url is required")
        self._app_id = app_id
        self._installation_id = installation_id
        self._private_key = private_key_pem
        self._base_url = base_url.rstrip("/")
        self._http = http_client
        self._lock = mint_lock
        self._cached: InstallationToken | None = None

    async def get_installation_token(self) -> InstallationToken:
        """Return a cached IAT or mint a fresh one when near expiry."""
        cached = self._cached
        if cached is not None and _has_lifetime_left(cached.expires_at):
            return cached
        return await self.refresh_installation_token()

    async def refresh_installation_token(self) -> InstallationToken:
        """Force-mint an unscoped IAT and refresh the cache.

        Under the lock, double-check the cache — another coroutine may
        have minted while we waited.  This keeps the API-bearer IAT
        shared across concurrent adapter calls within one process.
        """
        async with self._lock:
            if self._cached is not None and _has_lifetime_left(
                self._cached.expires_at,
            ):
                return self._cached
            token = await self._mint_installation_token(repositories=None)
            self._cached = token
            return token

    async def mint_push_token(self, repo: str | None = None) -> PushToken:
        """Always mint a fresh IAT, optionally narrowed to one repository.

        ``repo`` is the ``owner/repo`` slug every adapter carries as
        ``provider_repo_id``.  When set, the IAT is scoped only to that repo
        via the ``repositories`` body field — a leaked push token grants
        access to one repo rather than the whole installation.  When
        ``None``, the IAT carries the full installation scope.

        GitHub's body takes the repository NAME, not the slug: the
        installation already fixes the owner, and ``owner/repo`` is a name
        GitHub does not know — it refuses the whole mint with 422. Sending
        the slug made every narrowed mint fail, which nothing noticed because
        no installation had ever been connected to this deployment.

        Always mints afresh (never reuses the cached API-bearer IAT)
        because the git-push path deserves its own full-TTL token and
        may want a different (narrower) scope than the cached one.
        """
        async with self._lock:
            repositories = [_repository_name(repo)] if repo is not None else None
            try:
                token = await self._mint_installation_token(repositories=repositories)
            except _MintRefusedError as exc:
                # 422 on a narrowed mint: the repository is not in this installation
                # (measured 2026-09-28 on keycloak/keycloak). GitHub's own words say
                # neither which repository nor what opens it.
                if repo is None or exc.status_code != _UNREACHABLE_REPOSITORY:
                    raise
                owner = repo.split("/", 1)[0]
                msg = (
                    f"the GitHub App installation {self._installation_id} cannot reach "
                    f"{repo} — install the GitHub App on {owner} to push, open pull "
                    f"requests or comment there; reading a public repository needs no "
                    f"installation"
                )
                raise RuntimeError(msg) from exc
        return PushToken(token=token.token, expires_at=token.expires_at)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _generate_app_jwt(self) -> str:
        """Sign an RS256 JWT authenticating as the GitHub App.

        Claims:
        * ``iss`` — the App's numeric ID as a string
        * ``iat`` — now − 10s (GitHub tolerates minor clock skew
          backwards; subtracting a small delta prevents off-by-one
          rejections from GitHub's clock)
        * ``exp`` — ``iat + 9min`` (GitHub caps at 10 min)
        """
        now = datetime.now(UTC)
        payload = {
            "iat": int((now - timedelta(seconds=10)).timestamp()),
            "exp": int((now + _APP_JWT_TTL).timestamp()),
            "iss": self._app_id,
        }
        return jwt.encode(payload, self._private_key, algorithm="RS256")

    async def _mint_installation_token(
        self,
        *,
        repositories: list[str] | None,
    ) -> InstallationToken:
        """POST to the installation access-token endpoint."""
        path = f"/app/installations/{self._installation_id}/access_tokens"
        body: dict[str, Any] = {}
        if repositories is not None:
            body["repositories"] = repositories
        app_jwt = self._generate_app_jwt()
        response = await self._http.post(
            f"{self._base_url}{path}",
            json=body,
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        if response.status_code >= 400:
            raise _MintRefusedError(
                response.status_code,
                f"GitHub installation-token mint failed "
                f"(HTTP {response.status_code}): {response.text[:200]}",
            )
        payload = response.json()
        try:
            token = str(payload["token"])
            expires_at_iso = str(payload["expires_at"])
        except (KeyError, TypeError) as exc:
            raise RuntimeError(
                f"malformed installation-token response: {payload!r}",
            ) from exc
        return InstallationToken(
            token=token,
            expires_at=datetime.fromisoformat(expires_at_iso),
        )


def _has_lifetime_left(expires_at: datetime) -> bool:
    return expires_at > datetime.now(UTC) + _REFRESH_BUFFER


def _repository_name(slug: str) -> str:
    """The bare repository name of an ``owner/repo`` slug (a bare name passes through)."""
    return slug.rsplit("/", 1)[-1]
