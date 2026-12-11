"""Unit tests for the role RPCs the open authz-service carries (ADR-041, phase 6.1).

Listing roles and grants, purging a moved project's roles and assigning roles stay open;
creating, editing and deleting a role and editing its matrix are a build's extension
(OC-D20) — `test_the_open_build_has_no_custom_roles.py` here, the custom-role tests in the paid
build.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.authz.v1 import (
    AssignRoleRequest,
    ListPermissionsRequest,
    ListRoleMembersRequest,
    ListRolesRequest,
    ListUserRolesRequest,
    PurgeProjectRolesRequest,
    UnassignRoleRequest,
)
from authz_service.models import Permission, Role
from authz_service.servicer import AuthzServiceImpl


@pytest.fixture(autouse=True)
def _no_nats(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "authz_service.servicer.publish_permissions_changed", AsyncMock(),
    )


def _role(**kw: object) -> Role:
    defaults: dict[str, object] = {
        "id": "r-1", "company_id": "c-1", "name": "dev", "description": "",
        "is_system": False, "project_id": "",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
        "deleted_at": None,
    }
    defaults.update(kw)
    return Role(**defaults)


def _perm(**kw: object) -> Permission:
    defaults: dict[str, object] = {
        "id": "p-1", "role_id": "r-1", "resource_type": "project_feature",
        "scope_id": "*", "feature": "code", "action": "view", "effect": 1,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    defaults.update(kw)
    return Permission(**defaults)


@pytest.fixture
def repo() -> MagicMock:
    r = MagicMock()
    r.get_role_by_name = AsyncMock(return_value=None)
    r.create_role = AsyncMock(return_value=_role())
    r.list_roles = AsyncMock(return_value=[_role()])
    r.update_role = AsyncMock(return_value=_role(name="developer"))
    r.soft_delete_role = AsyncMock(
        return_value=_role(deleted_at=datetime(2026, 2, 1, tzinfo=UTC)),
    )
    r.get_role = AsyncMock(return_value=_role())
    r.list_role_user_ids = AsyncMock(return_value=["u-1", "u-2"])
    r.list_role_ids_for_user = AsyncMock(return_value=["r-1"])
    r.set_permission = AsyncMock(return_value=_perm())
    r.delete_permission = AsyncMock(return_value=True)
    r.list_permissions = AsyncMock(return_value=[_perm()])
    r.assign_role = AsyncMock(return_value=MagicMock())
    r.unassign_role = AsyncMock(return_value=True)
    return r


@pytest.fixture
def svc(repo: MagicMock) -> AuthzServiceImpl:
    return AuthzServiceImpl(repo)


@pytest.mark.asyncio
class TestRoleCrud:
    async def test_list(self, svc: AuthzServiceImpl) -> None:
        resp = await svc.list_roles(ListRolesRequest(company_id="c-1"))
        assert len(resp.roles) == 1



@pytest.mark.asyncio
class TestPurgeProjectRoles:
    async def test_purges_project_scoped_roles(
        self, svc: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        from authz_service import servicer as mod

        # Two project-scoped roles for proj-9, each with two members.
        repo.list_roles = AsyncMock(
            return_value=[
                _role(id="r-a", project_id="proj-9"),
                _role(id="r-b", project_id="proj-9"),
            ],
        )
        repo.list_role_user_ids = AsyncMock(return_value=["u-1", "u-2"])
        resp = await svc.purge_project_roles(
            PurgeProjectRolesRequest(company_id="c-1", project_id="proj-9"),
        )
        assert resp.removed_count == 2
        # Only proj-9's roles were queried (scoped to the project).
        repo.list_roles.assert_awaited_once_with("c-1", project_id="proj-9")
        assert repo.soft_delete_role.await_count == 2
        # Every member of every purged role had their cache invalidated.
        assert mod.publish_permissions_changed.await_count == 4  # type: ignore[attr-defined]

    async def test_empty_when_no_roles(
        self, svc: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        repo.list_roles = AsyncMock(return_value=[])
        resp = await svc.purge_project_roles(
            PurgeProjectRolesRequest(company_id="c-1", project_id="proj-9"),
        )
        assert resp.removed_count == 0
        repo.soft_delete_role.assert_not_awaited()

    async def test_skips_system_roles(
        self, svc: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        # Defence-in-depth: a system role in the set is never soft-deleted.
        repo.list_roles = AsyncMock(
            return_value=[
                _role(id="r-sys", project_id="proj-9", is_system=True),
                _role(id="r-usr", project_id="proj-9"),
            ],
        )
        resp = await svc.purge_project_roles(
            PurgeProjectRolesRequest(company_id="c-1", project_id="proj-9"),
        )
        assert resp.removed_count == 1
        assert repo.soft_delete_role.await_count == 1
        assert repo.soft_delete_role.await_args.args[0] == "r-usr"

    async def test_missing_ids_rejected(self, svc: AuthzServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as e:
            await svc.purge_project_roles(
                PurgeProjectRolesRequest(company_id="", project_id="proj-9"),
            )
        assert e.value.status == grpclib.const.Status.INVALID_ARGUMENT
        with pytest.raises(grpclib.GRPCError) as e2:
            await svc.purge_project_roles(
                PurgeProjectRolesRequest(company_id="c-1", project_id=""),
            )
        assert e2.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestPermissionMatrix:
    async def test_list(self, svc: AuthzServiceImpl) -> None:
        resp = await svc.list_permissions(ListPermissionsRequest(role_id="r-1"))
        assert resp.permissions[0].feature == "code"




@pytest.mark.asyncio
class TestAssignments:
    async def test_assign_publishes(
        self, svc: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        from authz_service import servicer as mod

        await svc.assign_role(AssignRoleRequest(role_id="r-1", user_id="u-9"))
        repo.assign_role.assert_awaited_once_with("r-1", "u-9")
        mod.publish_permissions_changed.assert_awaited_once_with("c-1", "u-9")  # type: ignore[attr-defined]

    async def test_assign_role_missing(
        self, svc: AuthzServiceImpl, repo: MagicMock,
    ) -> None:
        repo.get_role.return_value = None
        with pytest.raises(grpclib.GRPCError) as e:
            await svc.assign_role(AssignRoleRequest(role_id="missing", user_id="u-9"))
        assert e.value.status == grpclib.const.Status.NOT_FOUND
        repo.assign_role.assert_not_awaited()

    async def test_unassign(self, svc: AuthzServiceImpl) -> None:
        resp = await svc.unassign_role(UnassignRoleRequest(role_id="r-1", user_id="u-1"))
        assert resp.removed is True

    async def test_list_role_members(self, svc: AuthzServiceImpl) -> None:
        resp = await svc.list_role_members(ListRoleMembersRequest(role_id="r-1"))
        assert list(resp.user_ids) == ["u-1", "u-2"]

    async def test_list_user_roles(self, svc: AuthzServiceImpl) -> None:
        resp = await svc.list_user_roles(
            ListUserRolesRequest(user_id="u-1", company_id="c-1"),
        )
        assert list(resp.role_ids) == ["r-1"]
