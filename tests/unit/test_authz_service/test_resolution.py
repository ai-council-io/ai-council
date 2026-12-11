"""Permission-resolution lattice + CheckPermission handlers (ADR-041, phase 2.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.authz.v1 import (
    BatchCheckPermissionRequest,
    CheckPermissionRequest,
    GetEffectivePermissionsRequest,
    PermissionCheck,
)
from ai_council_shared.authz_resolution import Grant, is_allowed, resolve_effect
from authz_service.models import CompanyMember, Permission
from authz_service.servicer import AuthzServiceImpl


def _g(
    *, resource_type: str = "project_feature", scope_id: str = "proj-1",
    feature: str = "knowledge", action: str = "view", effect: int = 1,
) -> Grant:
    return Grant(
        resource_type=resource_type, scope_id=scope_id, feature=feature,
        action=action, effect=effect,
    )


class TestResolveEffectTruthTable:
    def test_undefined_only_is_deny(self) -> None:
        assert resolve_effect([]) is False

    def test_allow_only(self) -> None:
        assert resolve_effect([1]) is True

    def test_deny_only(self) -> None:
        assert resolve_effect([0]) is False

    def test_deny_overrides_allow(self) -> None:
        assert resolve_effect([1, 0]) is False
        assert resolve_effect([0, 1]) is False

    def test_multiple_allows(self) -> None:
        assert resolve_effect([1, 1]) is True


class TestIsAllowed:
    def test_exact_allow(self) -> None:
        assert is_allowed([_g(effect=1)], "project_feature", "proj-1", "knowledge", "view")

    def test_no_match_default_deny(self) -> None:
        assert not is_allowed([_g(feature="code")], "project_feature", "proj-1", "knowledge", "view")

    def test_wildcard_scope_matches_any_project(self) -> None:
        assert is_allowed([_g(scope_id="*", effect=1)], "project_feature", "proj-9", "knowledge", "view")

    def test_specific_deny_beats_wildcard_allow(self) -> None:
        perms = [_g(scope_id="*", effect=1), _g(scope_id="proj-1", effect=0)]
        assert not is_allowed(perms, "project_feature", "proj-1", "knowledge", "view")

    def test_action_mismatch_deny(self) -> None:
        assert not is_allowed([_g(action="edit")], "project_feature", "proj-1", "knowledge", "view")

    def test_settings_empty_scope(self) -> None:
        perms = [_g(resource_type="settings", scope_id="", feature="user_management", action="edit", effect=1)]
        assert is_allowed(perms, "settings", "", "user_management", "edit")


def _member(*, is_mgr: bool = False, status: str = "active", deleted: datetime | None = None) -> CompanyMember:
    return CompanyMember(
        id="m", company_id="c", user_id="u", is_company_manager=is_mgr, status=status,
        created_at=datetime(2026, 1, 1, tzinfo=UTC), deleted_at=deleted,
    )


def _perm(**kw: object) -> Permission:
    defaults: dict[str, object] = {
        "id": "p", "role_id": "r", "resource_type": "project_feature",
        "scope_id": "proj-1", "feature": "knowledge", "action": "view", "effect": 1,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    defaults.update(kw)
    return Permission(**defaults)


def _check(
    *, rt: str = "project_feature", scope: str = "proj-1",
    feat: str = "knowledge", act: str = "view",
) -> PermissionCheck:
    return PermissionCheck(resource_type=rt, scope_id=scope, feature=feat, action=act)


@pytest.fixture
def repo() -> MagicMock:
    r = MagicMock()
    r.get_company_member = AsyncMock(return_value=_member())
    # ADR-041: resolution now also gates on the company being active.
    r.get_company = AsyncMock(return_value=MagicMock(status="active"))
    r.list_role_ids_for_user = AsyncMock(return_value=["r1"])
    r.list_permissions_for_roles = AsyncMock(return_value=[_perm(effect=1)])
    return r


@pytest.fixture
def servicer(repo: MagicMock) -> AuthzServiceImpl:
    return AuthzServiceImpl(repo)


@pytest.mark.asyncio
class TestCheckPermission:
    async def test_platform_admin_bypass(self, servicer: AuthzServiceImpl, repo: MagicMock) -> None:
        resp = await servicer.check_permission(
            CheckPermissionRequest(user_id="u", company_id="c", check=_check(), is_platform_admin=True),
        )
        assert resp.allowed is True
        repo.get_company_member.assert_not_awaited()

    async def test_non_member_denied(self, servicer: AuthzServiceImpl, repo: MagicMock) -> None:
        repo.get_company_member.return_value = None
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False

    async def test_soft_removed_member_denied(self, servicer: AuthzServiceImpl, repo: MagicMock) -> None:
        repo.get_company_member.return_value = _member(deleted=datetime(2026, 2, 1, tzinfo=UTC))
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False

    async def test_company_manager_bypass(self, servicer: AuthzServiceImpl, repo: MagicMock) -> None:
        repo.get_company_member.return_value = _member(is_mgr=True)
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is True
        repo.list_permissions_for_roles.assert_not_awaited()

    async def test_owner_bypass(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.check_permission(
            CheckPermissionRequest(user_id="u", company_id="c", check=_check(), is_resource_owner=True),
        )
        assert resp.allowed is True

    async def test_allow_via_permission(self, servicer: AuthzServiceImpl) -> None:
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is True

    async def test_deny_via_permission(self, servicer: AuthzServiceImpl, repo: MagicMock) -> None:
        repo.list_permissions_for_roles.return_value = [_perm(effect=0)]
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False

    async def test_no_permission_default_deny(self, servicer: AuthzServiceImpl, repo: MagicMock) -> None:
        repo.list_permissions_for_roles.return_value = []
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False

    async def test_suspended_company_denies_member(
        self, servicer: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        # F2: a suspended company freezes access even with a valid grant.
        repo.get_company.return_value = MagicMock(status="suspended")
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False

    async def test_suspended_company_denies_manager(
        self, servicer: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        # F2: even a company manager is frozen out of a suspended company.
        repo.get_company_member.return_value = _member(is_mgr=True)
        repo.get_company.return_value = MagicMock(status="suspended")
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False

    async def test_deleted_company_denies(
        self, servicer: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        repo.get_company.return_value = None
        resp = await servicer.check_permission(CheckPermissionRequest(user_id="u", company_id="c", check=_check()))
        assert resp.allowed is False


@pytest.mark.asyncio
async def test_batch_check_permission(servicer: AuthzServiceImpl) -> None:
    req = BatchCheckPermissionRequest(
        user_id="u", company_id="c", checks=[_check(), _check(act="edit")],
    )
    resp = await servicer.batch_check_permission(req)
    assert resp.allowed == [True, False]  # view has a grant, edit does not


@pytest.mark.asyncio
async def test_get_effective_permissions(servicer: AuthzServiceImpl, repo: MagicMock) -> None:
    repo.get_company_member.return_value = _member(is_mgr=True)
    resp = await servicer.get_effective_permissions(
        GetEffectivePermissionsRequest(user_id="u", company_id="c"),
    )
    assert resp.is_company_manager is True
    assert resp.access_enabled is True
    assert len(resp.permissions) == 1
    assert resp.permissions[0].allow is True


@pytest.mark.asyncio
async def test_get_effective_removed_member_is_empty(
    servicer: AuthzServiceImpl, repo: MagicMock,
) -> None:
    # F1: a soft-removed member must resolve to NO grants (was leaking the
    # role's permissions because GetEffectivePermissions did not gate on
    # membership — the gateway's cached path then kept the user's access).
    repo.get_company_member.return_value = _member(
        deleted=datetime(2026, 2, 1, tzinfo=UTC),
    )
    resp = await servicer.get_effective_permissions(
        GetEffectivePermissionsRequest(user_id="u", company_id="c"),
    )
    assert resp.is_company_manager is False
    assert resp.access_enabled is False
    assert list(resp.permissions) == []
    repo.list_permissions_for_roles.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_effective_non_member_is_empty(
    servicer: AuthzServiceImpl, repo: MagicMock,
) -> None:
    repo.get_company_member.return_value = None
    resp = await servicer.get_effective_permissions(
        GetEffectivePermissionsRequest(user_id="u", company_id="c"),
    )
    assert resp.is_company_manager is False
    assert resp.access_enabled is False
    assert list(resp.permissions) == []


@pytest.mark.asyncio
async def test_get_effective_suspended_company_is_empty(
    servicer: AuthzServiceImpl, repo: MagicMock,
) -> None:
    # F2: effective permissions are empty when the company is suspended.
    repo.get_company_member.return_value = _member(is_mgr=True)
    repo.get_company.return_value = MagicMock(status="suspended")
    resp = await servicer.get_effective_permissions(
        GetEffectivePermissionsRequest(user_id="u", company_id="c"),
    )
    assert resp.is_company_manager is False
    assert resp.access_enabled is False
    assert list(resp.permissions) == []
