"""The permission stub must not be more permissive than it claims.

These tests guard the guard: if :func:`stub_permissions` ever regresses into a
blanket allow, the failure mode it was written to prevent (a gate added later
to a stubbed module passing silently) comes back — and only these tests would
notice, because every route test would still be green.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.authz_cache import permission_cache

from tests.unit.api_gateway.authz_stubs import stub_permissions

pytestmark = pytest.mark.asyncio


async def _check(**kwargs: object) -> bool:
    defaults: dict[str, object] = {
        "user_id": "u-1",
        "company_id": "co-1",
        "is_platform_admin": False,
        "scope_id": "p-1",
        "action": "view",
    }
    defaults.update(kwargs)
    return await permission_cache.check(MagicMock(), **defaults)  # type: ignore[arg-type]


async def test_allows_only_the_listed_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("settings", "vms")])
    assert await _check(resource_type="settings", feature="vms") is True


async def test_denies_a_pair_it_was_not_told_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole point: a gate added later must NOT ride on someone else's stub."""
    stub_permissions(monkeypatch, allow=[("settings", "vms")])
    assert await _check(resource_type="project_feature", feature="settings") is False


async def test_denies_a_different_feature_of_the_same_resource_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a mistyped feature name in a route's gate."""
    stub_permissions(monkeypatch, allow=[("settings", "vms")])
    assert await _check(resource_type="settings", feature="vm") is False


async def test_falls_through_to_the_real_lattice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(
        monkeypatch,
        grants=(
            Grant(
                resource_type="project_feature",
                scope_id="p-1",
                feature="code",
                action="view",
                effect=1,
            ),
        ),
    )
    assert await _check(resource_type="project_feature", feature="code") is True
    assert await _check(resource_type="project_feature", feature="quality") is False


async def test_company_manager_bypass_is_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch)
    assert await _check(resource_type="project_feature", feature="code") is False

    stub_permissions(monkeypatch, is_company_manager=True)
    assert await _check(resource_type="project_feature", feature="code") is True


async def test_suspended_member_is_denied_everything_it_does_not_shortcut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(
        monkeypatch, is_company_manager=True, access_enabled=False,
    )
    assert await _check(resource_type="project_feature", feature="code") is False


async def test_never_touches_the_grpc_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Falling through to the REAL get_effective would read truthy MagicMock
    attributes off the pool and allow by accident — the bug this module exists
    to prevent. The stub must answer from its own declared state."""
    pool = MagicMock()
    stub_permissions(monkeypatch)
    await permission_cache.check(
        pool,
        user_id="u-1",
        company_id="co-1",
        is_platform_admin=False,
        resource_type="project_feature",
        scope_id="p-1",
        feature="code",
        action="view",
    )
    pool.authz.get_effective_permissions.assert_not_called()
