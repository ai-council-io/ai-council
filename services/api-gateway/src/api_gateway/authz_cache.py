"""Gateway permission cache (ADR-041, phase 2.3.a).

A per-process TTL cache of each ``(user, company)``'s effective permission set,
fetched from authz-service's ``GetEffectivePermissions`` and evaluated in-memory
with the shared deny-override lattice. Route gates (phase 3) call :meth:`check`.

Plain fail-closed (ADR-041 §3.7, user decision): within the TTL the cached set is
served; once it expires a fresh fetch is required, and if authz is unreachable
then the check denies (no stale-grace beyond the TTL). Platform admins
short-circuit to ALLOW before any authz round-trip.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from ai_council_proto.ai_council.authz.v1 import GetEffectivePermissionsRequest
from ai_council_shared.authz_resolution import Grant, is_allowed
from grpclib import GRPCError

from api_gateway.config import settings
from api_gateway.grpc_clients import GRPCClientPool

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EffectivePermissions:
    is_company_manager: bool
    grants: tuple[Grant, ...]
    # ADR-041: False when the user's membership is inactive OR their company is
    # suspended/deleted. The gateway must deny ALL access (including the owner /
    # manager bypass) when this is False — a frozen tenant is fully frozen.
    access_enabled: bool = True


class PermissionCache:
    """TTL cache + in-memory permission check for the gateway."""

    def __init__(self) -> None:
        # (user_id, company_id) -> (effective set, monotonic fetch time)
        self._cache: dict[tuple[str, str], tuple[EffectivePermissions, float]] = {}

    async def get_effective(
        self, grpc_pool: GRPCClientPool, user_id: str, company_id: str,
    ) -> EffectivePermissions | None:
        """Return the cached/fresh effective set, or None when unresolvable.

        None means "fail closed" — an expired/absent cache plus an unreachable
        authz-service. Callers must treat None as DENY.
        """
        key = (user_id, company_id)
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and now - cached[1] < settings.authz_cache_ttl_seconds:
            return cached[0]
        try:
            resp = await grpc_pool.authz.get_effective_permissions(
                GetEffectivePermissionsRequest(user_id=user_id, company_id=company_id),
            )
        except (RuntimeError, GRPCError):
            logger.warning(
                "authz unavailable resolving permissions for %s/%s — fail-closed",
                user_id, company_id,
            )
            return None
        eff = EffectivePermissions(
            is_company_manager=resp.is_company_manager,
            access_enabled=resp.access_enabled,
            grants=tuple(
                Grant(
                    p.resource_type, p.scope_id, p.feature, p.action,
                    1 if p.allow else 0,
                )
                for p in resp.permissions
            ),
        )
        self._cache[key] = (eff, now)
        return eff

    async def check(
        self,
        grpc_pool: GRPCClientPool,
        *,
        user_id: str,
        company_id: str,
        is_platform_admin: bool,
        resource_type: str,
        scope_id: str,
        feature: str,
        action: str,
        is_owner: bool = False,
    ) -> bool:
        """Whether the user may perform the action (bypasses + cached lattice)."""
        if is_platform_admin:
            return True
        eff = await self.get_effective(grpc_pool, user_id, company_id)
        if eff is None:
            return False  # fail-closed
        if not eff.access_enabled:
            # Removed member or suspended/deleted company → frozen, no bypass.
            return False
        if eff.is_company_manager:
            return True
        if is_owner:
            return True
        return is_allowed(eff.grants, resource_type, scope_id, feature, action)

    def invalidate(self, user_id: str, company_id: str) -> None:
        self._cache.pop((user_id, company_id), None)

    def invalidate_company(self, company_id: str) -> None:
        for key in [k for k in self._cache if k[1] == company_id]:
            self._cache.pop(key, None)

    def clear(self) -> None:
        self._cache.clear()


# Process-wide singleton shared by route gates (phase 3) and the NATS cache-buster
# (phase 2.3.b).
permission_cache = PermissionCache()
