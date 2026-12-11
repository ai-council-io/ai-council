"""Tests for the gateway permission cache (ADR-041, phase 2.3.a)."""

from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from api_gateway import authz_cache as ac
from api_gateway.authz_cache import PermissionCache
from grpclib import GRPCError


@dataclass
class _EP:
    resource_type: str = "project_feature"
    scope_id: str = "p1"
    feature: str = "knowledge"
    action: str = "view"
    allow: bool = True


@dataclass
class _Resp:
    is_company_manager: bool = False
    permissions: list[_EP] = field(default_factory=list)
    access_enabled: bool = True


def _pool(resp: _Resp | None = None, exc: BaseException | None = None) -> MagicMock:
    pool = MagicMock()
    pool.authz = MagicMock()
    pool.authz.get_effective_permissions = AsyncMock(
        return_value=resp if resp is not None else _Resp(), side_effect=exc,
    )
    return pool


async def _check(
    cache: PermissionCache,
    pool: MagicMock,
    *,
    is_platform_admin: bool = False,
    is_owner: bool = False,
) -> bool:
    """Run a fixed project_feature/p1/knowledge/view check with overridable bypasses."""
    return await cache.check(
        pool,
        user_id="u",
        company_id="c",
        is_platform_admin=is_platform_admin,
        resource_type="project_feature",
        scope_id="p1",
        feature="knowledge",
        action="view",
        is_owner=is_owner,
    )


@pytest.mark.asyncio
class TestGetEffective:
    async def test_miss_fetches_and_caches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1000.0)
        cache = PermissionCache()
        pool = _pool(_Resp(is_company_manager=True, permissions=[_EP(allow=True)]))
        eff = await cache.get_effective(pool, "u", "c")
        assert eff is not None and eff.is_company_manager is True
        assert len(eff.grants) == 1 and eff.grants[0].effect == 1
        await cache.get_effective(pool, "u", "c")  # within TTL → no refetch
        assert pool.authz.get_effective_permissions.await_count == 1

    async def test_expired_refetches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = {"now": 1000.0}
        monkeypatch.setattr(ac.time, "monotonic", lambda: clock["now"])
        cache = PermissionCache()
        pool = _pool(_Resp())
        await cache.get_effective(pool, "u", "c")
        clock["now"] += ac.settings.authz_cache_ttl_seconds + 1
        await cache.get_effective(pool, "u", "c")
        assert pool.authz.get_effective_permissions.await_count == 2

    async def test_fail_closed_on_authz_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1000.0)
        cache = PermissionCache()
        pool = _pool(exc=GRPCError(grpclib.const.Status.UNAVAILABLE))
        assert await cache.get_effective(pool, "u", "c") is None

    async def test_expired_plus_down_denies(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = {"now": 1000.0}
        monkeypatch.setattr(ac.time, "monotonic", lambda: clock["now"])
        cache = PermissionCache()
        pool = _pool(_Resp(permissions=[_EP(allow=True)]))
        assert await _check(cache, pool) is True
        clock["now"] += ac.settings.authz_cache_ttl_seconds + 1
        pool.authz.get_effective_permissions.side_effect = GRPCError(
            grpclib.const.Status.UNAVAILABLE,
        )
        assert await _check(cache, pool) is False


@pytest.mark.asyncio
class TestCheck:
    async def test_platform_admin_bypass_no_fetch(self) -> None:
        cache = PermissionCache()
        pool = _pool()
        assert await _check(cache, pool, is_platform_admin=True) is True
        pool.authz.get_effective_permissions.assert_not_awaited()

    async def test_company_manager_bypass(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp(is_company_manager=True))
        assert await _check(cache, pool) is True

    async def test_owner_bypass(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp())  # not manager, no grants
        assert await _check(cache, pool, is_owner=True) is True

    async def test_access_disabled_denies_owner(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # F2/F1: a frozen tenant (suspended company / removed member) denies even
        # the project owner — access_enabled overrides every bypass.
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp(access_enabled=False))
        assert await _check(cache, pool, is_owner=True) is False

    async def test_access_disabled_denies_manager(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp(is_company_manager=True, access_enabled=False))
        assert await _check(cache, pool) is False

    async def test_lattice_allow(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp(permissions=[_EP(allow=True)]))
        assert await _check(cache, pool) is True

    async def test_lattice_deny_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp(permissions=[_EP(scope_id="*", allow=True), _EP(scope_id="p1", allow=False)]))
        assert await _check(cache, pool) is False

    async def test_lattice_default_deny(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
        cache = PermissionCache()
        pool = _pool(_Resp())  # no grants
        assert await _check(cache, pool) is False


@pytest.mark.asyncio
async def test_invalidate_forces_refetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
    cache = PermissionCache()
    pool = _pool(_Resp())
    await cache.get_effective(pool, "u", "c")
    cache.invalidate("u", "c")
    await cache.get_effective(pool, "u", "c")
    assert pool.authz.get_effective_permissions.await_count == 2


@pytest.mark.asyncio
async def test_clear_forces_refetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ac.time, "monotonic", lambda: 1.0)
    cache = PermissionCache()
    pool = _pool(_Resp())
    await cache.get_effective(pool, "u", "c")
    cache.clear()
    await cache.get_effective(pool, "u", "c")
    assert pool.authz.get_effective_permissions.await_count == 2
