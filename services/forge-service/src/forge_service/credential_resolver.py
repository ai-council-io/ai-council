"""Per-user forge credential resolver (M3, ADR-024, ADR-213).

Each user registers their own OAuth application on a forge they connect with a credential
of their own — GitLab, Bitbucket (Settings -> Git Forges) — and it lands in the
state-service ``forge_credential`` table, read here via ``GetForgeCredential``. The row
carries all three values — ``client_id``, ``client_secret`` AND the ``base_url`` of the
instance that issued them — because a client_id is meaningless on any other instance
(migration 044, ADR-041 multi-instance). Before that the GitLab instance was one
deployment-wide ``system_config`` row, which meant an admin editing it silently invalidated
every user's application and nothing could check that an application belonged to the
configured instance.

This mirrors the shape and caching semantics of
:class:`~forge_service.system_config_cache.SystemConfigReader`, but keyed
on ``(provider, user_id)`` instead of a config key:

* **Per-key locks** — concurrent ``get_credential(user_id, provider)`` calls
  coalesce to one upstream fetch; distinct users never block each other.
* **Negative caching** — an unconfigured user (no credential row, or one
  missing any of id / secret / base_url) caches ``None`` for the TTL so a
  "not configured" path doesn't hammer state-service.
* **No error caching** — gRPC errors propagate to the caller and are not
  cached; a retry after the operator/user fixes config hits state-service
  again.
* **Monotonic clock** — wall-clock jumps don't prematurely invalidate or
  hold stale entries.
* **Manual invalidate / clear** — exposed so a credential rotation can
  drop the cached tuple without waiting for the TTL. The adapter resolver
  revalidates on every lookup, including hits, to see changes by other processes.

Single instance per forge-service process — wired in
:func:`~forge_service.bootstrap.build_forge_deps` and injected into both
:class:`~forge_service.factory.ForgeProviderFactory` (adapter token
providers) and :class:`~forge_service.flow_provider.OAuthFlowProvider`
(OAuth flow handlers).
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.state.v1 import (
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
)
from ai_council_shared.forge_providers import AuthMethod, forge_provider

from forge_service.oauth_dialect import AppCredentials


class _StateForgeCredentialClient(Protocol):
    """Narrow subset of ``StateServiceStub`` — only the RPC we depend on."""

    async def get_forge_credential(
        self,
        get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        ...


@dataclass(frozen=True, slots=True)
class UserForgeCredential:
    """How one user reaches one forge, resolved from their own ``forge_credential`` row.

    ``base_url`` is the instance that ISSUED the application: a client_id is meaningless on
    any other instance, so the three are one unit and are resolved — and stored — together
    (migration 044, ADR-041 multi-instance).
    """

    auth_method: AuthMethod
    client_id: str
    client_secret: str
    base_url: str
    revision: str = ""

    @property
    def app(self) -> AppCredentials:
        """The person's OAuth application — only a credential of that method has one."""
        if self.auth_method is not AuthMethod.OAUTH_APP:
            msg = f"a {self.auth_method} connection has no OAuth application"
            raise RuntimeError(msg)
        return AppCredentials(
            client_id=self.client_id, client_secret=self.client_secret,
            instance_url=self.base_url, revision=self.revision,
        )


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    """One cached resolution (or negative ``None``) plus its expiry."""

    value: UserForgeCredential | None
    expires_at_monotonic: float


class ForgeCredentialResolver:
    """Per-user, per-forge TTL cache over the credential resolution.

    Construction::

        ForgeCredentialResolver(state_client=stub)
    """

    def __init__(
        self,
        *,
        state_client: _StateForgeCredentialClient,
        ttl_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._state = state_client
        self._ttl = float(ttl_seconds)
        self._clock = clock
        # (provider, user_id) -> cached resolution
        self._entries: dict[tuple[str, str], _CacheEntry] = {}
        # One asyncio.Lock per key — coalesces concurrent fetches without
        # serialising distinct users on each other.
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        # (provider, user_id) -> how many times the key was invalidated. A connect empties
        # the cache for its user, so anything built from an older generation — a warm
        # adapter — knows its credential may have changed kind under it (ADR-213).
        self._generations: dict[tuple[str, str], int] = {}

    async def get_credential(
        self, user_id: str, provider: str,
    ) -> UserForgeCredential | None:
        """Return how ``user_id`` reaches ``provider``, or ``None``.

        ``None`` means the user is not configured for that forge: no credential row, an
        OAuth-application row missing its ``client_id`` / ``client_secret``, or a row without
        its instance where the forge needs one. A pasted-token row resolves too — its
        ``auth_method`` says so, and it has no application. Cache misses trigger a single
        upstream fetch serialised by a per-key lock. Errors from state-service propagate to
        the caller and are not cached.
        """
        key = (provider, user_id)
        cached = self._entries.get(key)
        now = self._clock()
        if cached is not None and cached.expires_at_monotonic > now:
            return cached.value

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            # Re-check under the lock — another coroutine may have filled
            # the cache while we awaited.
            cached = self._entries.get(key)
            now = self._clock()
            if cached is not None and cached.expires_at_monotonic > now:
                return cached.value

            return await self._fetch_and_cache(key, now)

    async def revalidate(self, user_id: str, provider: str) -> UserForgeCredential | None:
        """Refresh the shared cache without counting an adapter lookup as a new connection."""
        key = (provider, user_id)
        async with self._locks.setdefault(key, asyncio.Lock()):
            return await self._fetch_and_cache(key, self._clock())

    async def fresh(self, user_id: str, provider: str) -> UserForgeCredential | None:
        """Serialize with in-flight fills so an older read cannot repopulate the cache."""
        key = (provider, user_id)
        async with self._locks.setdefault(key, asyncio.Lock()):
            self.invalidate(user_id, provider)
            return await self._fetch_and_cache(key, self._clock())

    def invalidate(self, user_id: str, provider: str | None = None) -> None:
        """Drop the cached entry for ``user_id`` on ``provider`` — on every forge when ``None``.

        The next :meth:`get_credential` refetches from state-service. Called on a
        credential rotation, and before a person's own click, to propagate faster than
        the TTL.
        """
        known = [*self._entries, *self._generations]
        keys = {key for key in known if key[1] == user_id}
        if provider is not None:
            keys = {(provider, user_id)}
        for key in keys:
            self._entries.pop(key, None)
            self._generations[key] = self._generations.get(key, 0) + 1

    def generation(self, user_id: str, provider: str) -> int:
        """How many times ``user_id``'s credential on ``provider`` was invalidated so far."""
        return self._generations.get((provider, user_id), 0)

    def clear(self) -> None:
        """Drop every cached entry.  Intended for tests and shutdown."""
        self._entries.clear()

    async def _fetch_and_cache(
        self, key: tuple[str, str], now: float,
    ) -> UserForgeCredential | None:
        """Caller already holds the per-key lock."""
        creds = await self._resolve(*key)
        self._entries[key] = _CacheEntry(
            value=creds,
            expires_at_monotonic=now + self._ttl,
        )
        return creds

    async def _resolve(self, provider: str, user_id: str) -> UserForgeCredential | None:
        # One read: the whole triple lives on the user's own row. There is no
        # deployment-wide instance any more, so there is nothing to check
        # before asking state-service and no way for the pair and the instance
        # to disagree.
        resp = await self._state.get_forge_credential(
            GetForgeCredentialRequest(user_id=user_id, provider=provider),
        )
        if not resp.found:
            return None
        # An empty method is a state-service older than migration 078: every row it holds
        # is an OAuth application.
        method = AuthMethod(resp.entry.auth_method or AuthMethod.OAUTH_APP)
        if method is AuthMethod.OAUTH_APP and not (resp.entry.client_id and resp.client_secret):
            return None
        if forge_provider(provider).needs_instance_url and not resp.entry.base_url:
            return None
        return UserForgeCredential(
            auth_method=method,
            client_id=resp.entry.client_id,
            client_secret=resp.client_secret,
            base_url=resp.entry.base_url, revision=resp.entry.forge_revision,
        )


__all__ = ["ForgeCredentialResolver", "UserForgeCredential"]
