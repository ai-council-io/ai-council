"""Truthful permission stubs for api-gateway route tests (ADR-041).

## Why this exists

Route tests must not have to satisfy the whole RBAC lattice just to exercise a
handler's translation logic, so every module stubs the permission cache. The
tempting shape is::

    async def _allow(_pool, **_kwargs) -> bool:
        return True
    monkeypatch.setattr(permission_cache, "check", _allow)

That stub is **more permissive than what its docstring claims**. It says "this
module's routes are gated on ``settings:vms``, allow it", but it allows every
permission question the module will ever ask. The failure mode is silent and
delayed: when a route in that module later grows a gate — or when an existing
gate's ``feature``/``action`` argument is mistyped — the tests keep passing and
nothing signals that authorization went unexercised. This was found when the
project-config endpoints moved onto the real lattice: the modules' blanket
stubs would have hidden a wrong feature name completely.

## The rule

Stub what you mean. :func:`stub_permissions` short-circuits ONLY the
(resource_type, feature) pairs a module deliberately grants itself; every other
question falls through to the REAL :meth:`PermissionCache.check`, resolved
against the effective set you declare here. A gate added later therefore denies
by default and the test fails loudly instead of passing for the wrong reason.

Do not fall back to the real ``get_effective``: it would call
``grpc_pool.authz`` on a MagicMock pool and read truthy attributes off the
mock — an accidental allow, which is the very bug this module prevents.
"""
from __future__ import annotations

from collections.abc import Iterable

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.authz_cache import (
    EffectivePermissions,
    PermissionCache,
    permission_cache,
)


def stub_permissions(
    monkeypatch: pytest.MonkeyPatch,
    *,
    allow: Iterable[tuple[str, str]] = (),
    is_company_manager: bool = False,
    is_platform_admin_bypass: bool = True,
    grants: tuple[Grant, ...] = (),
    access_enabled: bool = True,
) -> None:
    """Install a permission stub that only grants what it says it grants.

    Args:
        allow: ``(resource_type, feature)`` pairs answered True without
            consulting the lattice — the module's own subject under test, e.g.
            ``[("settings", "vms")]``. Everything else is resolved for real.
        is_company_manager: the caller manages the active company (bypasses
            every project-scoped check, exactly as in production).
        is_platform_admin_bypass: honour the caller's admin role. Leave True;
            set False only to prove a route does NOT rely on the admin bypass.
        grants: the caller's resolved grant list for the fall-through path.
        access_enabled: False models a suspended member / frozen company.
    """
    allowed = {(rt, feature) for rt, feature in allow}

    async def _effective(
        _pool: object, _uid: str, _cid: str,
    ) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=is_company_manager,
            grants=grants,
            access_enabled=access_enabled,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _effective)

    real_check = PermissionCache.check.__get__(permission_cache)

    async def _check(
        pool: object,
        *,
        resource_type: str,
        feature: str,
        is_platform_admin: bool = False,
        **kwargs: object,
    ) -> bool:
        if (resource_type, feature) in allowed:
            return True
        return await real_check(
            pool,
            resource_type=resource_type,
            feature=feature,
            is_platform_admin=is_platform_admin and is_platform_admin_bypass,
            **kwargs,
        )

    monkeypatch.setattr(permission_cache, "check", _check)
