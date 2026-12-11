"""TTL-cached reader over state-service ``GetSystemConfig`` (T1.11.b.a, ADR-024 / P1.11).

forge-service reads operator-level credentials (GitLab OAuth App,
GitHub App) lazily per RPC: see knowledge decision
``forge-service-boot-time-config-is-a-design-dead-end-runtime-editable-required-follow-up-to-t1-5-f``.
A naive "fetch on every call" would amplify state-service load on the
hot path (every OAuth refresh, every push-credential mint, every
adapter resolution); a 60-second TTL is the minimum cache that
prevents that amplification while keeping rotated credentials picked
up within a bounded window.

Design choices:

* **Per-key locks** — concurrent ``get(key)`` calls coalesce to one
  upstream fetch. Distinct keys do not block each other.
* **Negative caching** — ``found=false`` cached as ``None`` for the
  TTL. Otherwise a "provider not configured" path would hammer
  state-service indefinitely while operators set up OAuth Apps.
* **No error caching** — gRPC errors (e.g. ``FAILED_PRECONDITION`` when
  encryption keys are not configured, ``UNAVAILABLE`` for
  state-service outage) propagate to the caller and are **not**
  cached. A retry after the operator fixes the env hits state-service
  again rather than getting a stale failure.
* **Monotonic clock** (``time.monotonic``) — wall-clock jumps don't
  prematurely invalidate or hold stale entries.
* **Manual invalidate / clear** — exposed for the future NATS
  ``system_config.updated`` hook (T1.11.b.c can wire it without
  changing this module). TTL alone is sufficient per the design doc;
  NATS is an optional enhancement.
* **Fresh reads for a person** — :meth:`SystemConfigReader.get_fresh`.
  The cache exists for the machine's hot path (every token mint, every
  adapter resolve). A read a PERSON waits on — the settings page's status,
  the install button, the test button — must not be answered from it: the
  page's own load fills the cache, so the admin's save that follows was
  invisible for a minute (2026-09-28, the GitHub install button stayed "not
  configured" until a reload). ``get_fresh`` asks state-service and leaves
  its answer in the cache, so the hot path sees the new value from then on.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.state.v1 import (
    GetSystemConfigRequest,
    GetSystemConfigResponse,
)


class _StateConfigClient(Protocol):
    """Narrow subset of ``StateServiceStub`` we depend on."""

    async def get_system_config(
        self,
        get_system_config_request: GetSystemConfigRequest,
    ) -> GetSystemConfigResponse:
        ...


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    """One cached value (or sentinel-None) plus its expiry."""

    value: str | None
    expires_at_monotonic: float


class SystemConfigReader:
    """Per-key TTL cache over state-service ``GetSystemConfig``.

    Construction:

    ``SystemConfigReader(state_client=stub, ttl_seconds=60.0)``

    Single-process, single-instance — wire one in
    :func:`~forge_service.bootstrap.build_forge_deps` and inject into
    every consumer (factory, OAuth flow provider).  The cache lives
    for the lifetime of the forge-service process; a restart drops it,
    which is acceptable because the upstream state-service write path
    is the source of truth and warm-up is one round-trip per key.
    """

    def __init__(
        self,
        *,
        state_client: _StateConfigClient,
        ttl_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._state = state_client
        self._ttl = float(ttl_seconds)
        self._clock = clock
        self._entries: dict[str, _CacheEntry] = {}
        # One asyncio.Lock per key — coalesces concurrent fetches
        # without serialising distinct keys on each other.
        self._locks: dict[str, asyncio.Lock] = {}

    async def get(self, key: str) -> str | None:
        """Return the cached plaintext for ``key`` or ``None`` when
        state-service has no row.

        Cache misses (no entry / expired) trigger a single upstream
        ``GetSystemConfig`` call serialised by a per-key lock.  Errors
        from state-service propagate to the caller verbatim and are
        not cached — a retry after operator-side fix hits the
        backend again.
        """
        cached = self._entries.get(key)
        now = self._clock()
        if cached is not None and cached.expires_at_monotonic > now:
            return cached.value

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            # Re-check under the lock — another coroutine may have
            # filled the cache while we awaited.
            cached = self._entries.get(key)
            now = self._clock()
            if cached is not None and cached.expires_at_monotonic > now:
                return cached.value

            return await self._fetch_and_cache(key, now)

    async def get_fresh(self, key: str) -> str | None:
        """Read ``key`` from state-service now, and leave the answer in the cache.

        For reads a person waits on (see the module docstring). Serialised with
        :meth:`get` by the same per-key lock, so a concurrent cached read either
        waits for this answer or was already served. Errors propagate and are
        not cached, exactly as in :meth:`get`.
        """
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            return await self._fetch_and_cache(key, self._clock())

    async def invalidate(self, key: str) -> None:
        """Drop the cached entry for ``key``.

        The next :meth:`get` will refetch from state-service.  Safe to
        call for un-cached keys — no-op.  Hooked from the future NATS
        ``system_config.updated`` consumer (T1.11.b.c) so admin UI
        writes propagate to running forge-service workers without
        waiting for the TTL.
        """
        self._entries.pop(key, None)

    async def clear(self) -> None:
        """Drop every cached entry.

        Intended for tests and forge-service shutdown sequences.  Not
        used on the hot path.
        """
        self._entries.clear()

    async def _fetch_and_cache(self, key: str, now: float) -> str | None:
        """Caller already holds the per-key lock."""
        response = await self._state.get_system_config(
            GetSystemConfigRequest(key=key),
        )
        value = response.value if response.found else None
        self._entries[key] = _CacheEntry(
            value=value,
            expires_at_monotonic=now + self._ttl,
        )
        return value


# Re-exported for code paths that want to construct a cache around an
# explicit factory rather than the production state-service stub
# (mostly tests).  Real callers always go through ``SystemConfigReader``.
__all__ = ["SystemConfigReader"]


# Type alias used by downstream T1.11.b.b/c so they don't import the
# concrete class — keeps the surface narrow and swappable.
SystemConfigGetter = Callable[[str], Awaitable[str | None]]
