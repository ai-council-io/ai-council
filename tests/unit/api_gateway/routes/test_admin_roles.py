"""Tests for the admin role / permission-matrix REST surface (ADR-041 phase 6.1.b)."""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.admin_roles import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

CO = "co-1"


@dataclass
class _Role:
    id: str = "r-1"
    company_id: str = CO
    name: str = "dev"
    description: str = ""
    is_system: bool = False


@dataclass
class _Perm:
    resource_type: str = "project_feature"
    scope_id: str = "*"
    feature: str = "code"
    action: str = "view"
    effect: int = 1


@dataclass
class _ListRolesResp:
    roles: list[_Role] = field(default_factory=lambda: [_Role()])


@dataclass
class _RoleResp:
    role: _Role = field(default_factory=_Role)


@dataclass
class _PermResp:
    permission: _Perm = field(default_factory=_Perm)


@dataclass
class _ListPermResp:
    permissions: list[_Perm] = field(default_factory=lambda: [_Perm()])


@dataclass
class _MembersResp:
    user_ids: list[str] = field(default_factory=lambda: ["u-1"])


def _make_app(*, user_role: str = "admin") -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    authz = AsyncMock()
    authz.list_roles = AsyncMock(return_value=_ListRolesResp())
    authz.create_role = AsyncMock(return_value=_RoleResp())
    authz.update_role = AsyncMock(return_value=_RoleResp(role=_Role(name="developer")))
    authz.soft_delete_role = AsyncMock(return_value=_RoleResp())
    authz.list_permissions = AsyncMock(return_value=_ListPermResp())
    authz.set_permission = AsyncMock(return_value=_PermResp())
    authz.delete_permission = AsyncMock(return_value=MagicMock(deleted=True))
    authz.list_role_members = AsyncMock(return_value=_MembersResp())
    authz.assign_role = AsyncMock(return_value=MagicMock())
    authz.unassign_role = AsyncMock(return_value=MagicMock(removed=True))
    pool.authz = authz
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller"
        request.state.user_role = user_role
        request.state.company_id = CO
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
class TestRoleCrudAsAdmin:
    async def test_list(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/admin/roles", params={"company_id": CO})
        assert resp.status_code == 200
        assert resp.json()["roles"][0]["name"] == "dev"
        pool.authz.list_roles.assert_awaited()

    async def test_create(self) -> None:
        app, _pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/admin/roles",
                json={"company_id": CO, "name": "dev", "description": "x"},
            )
        assert resp.status_code == 201
        assert resp.json()["id"] == "r-1"

    async def test_set_permission(self) -> None:
        app, _pool = _make_app()
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/admin/roles/r-1/permissions",
                params={"company_id": CO},
                json={"resource_type": "project_feature", "scope_id": "*",
                      "feature": "code", "action": "view", "effect": 1},
            )
        assert resp.status_code == 200
        assert resp.json()["effect"] == 1

    async def test_assign_member(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/admin/roles/r-1/members",
                params={"company_id": CO}, json={"user_id": "u-9"},
            )
        assert resp.status_code == 201
        pool.authz.assign_role.assert_awaited_once()


@pytest.mark.asyncio
class TestGating:
    async def test_non_manager_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(is_company_manager=False, grants=())

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, pool = _make_app(user_role="user")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/admin/roles", params={"company_id": CO})
        assert resp.status_code == 403
        pool.authz.list_roles.assert_not_awaited()

    async def test_manager_allowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(is_company_manager=True, grants=())

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, _pool = _make_app(user_role="user")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/admin/roles", params={"company_id": CO})
        assert resp.status_code == 200

    async def test_foreign_role_is_404(self) -> None:
        # role-scoped op where the role id is not in the company's roles.
        app, pool = _make_app()
        pool.authz.list_roles = AsyncMock(return_value=_ListRolesResp(roles=[_Role(id="other")]))
        async with await _client(app) as c:
            resp = await c.patch(
                "/api/v1/admin/roles/r-1", params={"company_id": CO},
                json={"name": "x"},
            )
        assert resp.status_code == 404
        pool.authz.update_role.assert_not_awaited()


@pytest.mark.asyncio
async def test_authz_unavailable_503() -> None:
    app, pool = _make_app()
    pool.authz.list_roles = AsyncMock(side_effect=RuntimeError("Circuit breaker open"))
    async with await _client(app) as c:
        resp = await c.get("/api/v1/admin/roles", params={"company_id": CO})
    assert resp.status_code == 503  # noqa: PLR2004


@pytest.mark.asyncio
class TestUserManagementGrant:
    """ADR-120: a member holding `settings:user_management` administers the company's roles
    without managing the company — `view` reads them, `edit` changes them — and the grant is
    read in the company the request names."""

    @staticmethod
    def _holding(monkeypatch: pytest.MonkeyPatch, action: str, *, in_company: str = CO) -> None:
        from ai_council_shared.authz_resolution import Grant

        async def _eff(_pool: object, _uid: str, cid: str) -> EffectivePermissions:
            grants = (
                (Grant("settings", "", "user_management", action, 1),) if cid == in_company else ()
            )
            return EffectivePermissions(is_company_manager=False, grants=grants)

        monkeypatch.setattr(permission_cache, "get_effective", _eff)

    async def test_a_viewer_reads_roles_matrix_and_members(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._holding(monkeypatch, "view")
        app, _pool = _make_app(user_role="user")
        async with await _client(app) as c:
            reads = [
                await c.get("/api/v1/admin/roles", params={"company_id": CO}),
                await c.get("/api/v1/admin/roles/r-1/permissions", params={"company_id": CO}),
                await c.get("/api/v1/admin/roles/r-1/members", params={"company_id": CO}),
            ]
        assert [r.status_code for r in reads] == [200, 200, 200]

    async def test_a_viewer_changes_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._holding(monkeypatch, "view")
        app, pool = _make_app(user_role="user")
        async with await _client(app) as c:
            writes = [
                await c.post("/api/v1/admin/roles", json={"company_id": CO, "name": "x"}),
                await c.put(
                    "/api/v1/admin/roles/r-1/permissions", params={"company_id": CO},
                    json={"resource_type": "project_feature", "scope_id": "*",
                          "feature": "code", "action": "view", "effect": 1},
                ),
                await c.post(
                    "/api/v1/admin/roles/r-1/members", params={"company_id": CO},
                    json={"user_id": "u-9"},
                ),
            ]
        assert [r.status_code for r in writes] == [403, 403, 403]
        pool.authz.create_role.assert_not_awaited()
        pool.authz.set_permission.assert_not_awaited()
        pool.authz.assign_role.assert_not_awaited()

    async def test_an_editor_changes_roles_grants_and_assignments(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._holding(monkeypatch, "edit")
        app, _pool = _make_app(user_role="user")
        async with await _client(app) as c:
            created = await c.post("/api/v1/admin/roles", json={"company_id": CO, "name": "x"})
            granted = await c.put(
                "/api/v1/admin/roles/r-1/permissions", params={"company_id": CO},
                json={"resource_type": "project_feature", "scope_id": "*",
                      "feature": "code", "action": "view", "effect": 1},
            )
            assigned = await c.post(
                "/api/v1/admin/roles/r-1/members", params={"company_id": CO},
                json={"user_id": "u-9"},
            )
        assert [created.status_code, granted.status_code, assigned.status_code] == [201, 200, 201]

    async def test_a_grant_in_another_company_opens_nothing_here(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._holding(monkeypatch, "view", in_company="another-company")
        app, pool = _make_app(user_role="user")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/admin/roles", params={"company_id": CO})
        assert resp.status_code == 403
        pool.authz.list_roles.assert_not_awaited()
