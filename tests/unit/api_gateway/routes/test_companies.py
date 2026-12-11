"""Tests for company-context REST endpoints (ADR-041, phase 1.5.b).

Who may administer a company's members is decided by the gateway's permission cache — the same
source every other gate reads (ADR-120). This module models it from the memberships a test
declares: a membership row marked manager makes the caller a manager of that company, and an
inactive one freezes them there, exactly as authz-service derives the effective set.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.companies import router
from api_gateway.schemas.users import ContextDeliveryLimits
from fastapi import FastAPI, Request, Response
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@dataclass
class _Company:
    id: str = ""
    name: str = ""
    slug: str = ""


@dataclass
class _MembershipView:
    company: _Company = field(default_factory=_Company)
    is_company_manager: bool = False
    member_status: str = "active"


@dataclass
class _ListForUserResp:
    memberships: list[_MembershipView] = field(default_factory=list)


@dataclass
class _Member:
    user_id: str = ""
    company_id: str = ""
    is_company_manager: bool = False
    status: str = "active"


@dataclass
class _AddMemberResp:
    member: _Member = field(default_factory=_Member)


@dataclass
class _UserInfo:
    id: str = ""
    email: str = ""
    name: str = ""


@dataclass
class _ListMembersResp:
    members: list[_Member] = field(default_factory=list)


@dataclass
class _BatchUsersResp:
    users: list[_UserInfo] = field(default_factory=list)


@dataclass
class _GetByEmailResp:
    found: bool = False
    user: _UserInfo = field(default_factory=_UserInfo)


@dataclass
class _CreateUserResp:
    user: _UserInfo = field(default_factory=_UserInfo)


@dataclass
class _Role:
    id: str = ""
    name: str = ""


@dataclass
class _ListRolesResp:
    roles: list[_Role] = field(default_factory=list)


@dataclass
class _RoleMembersResp:
    user_ids: list[str] = field(default_factory=list)


@dataclass
class _ListCompaniesResp:
    companies: list[_Company] = field(default_factory=list)
    total: int = 0


@dataclass
class _UserDetail:
    id: str = ""
    email: str = ""
    name: str = ""
    role: str = "user"
    is_active: bool = True
    settings_json: str = ""


@dataclass
class _GetUserResp:
    user: _UserDetail = field(default_factory=_UserDetail)


@dataclass
class _ListUsersResp:
    users: list[_UserInfo] = field(default_factory=list)


@dataclass
class _Project:
    id: str = ""
    name: str = ""
    owner_id: str = ""


@dataclass
class _ProjectsResp:
    projects: list[_Project] = field(default_factory=list)


@dataclass
class _SetPwResp:
    success: bool = True
    error_detail: str = ""


# What the permission cache answers for the app built last: its memberships and grants.
_EFFECTIVE: dict[str, object] = {"memberships": [], "grants": ()}


@pytest.fixture(autouse=True)
def _effective_from_the_declared_memberships(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller's effective set in a company, derived as authz-service derives it."""

    async def _eff(_pool: object, _uid: str, company_id: str) -> EffectivePermissions:
        rows = [
            m for m in _EFFECTIVE["memberships"]  # type: ignore[attr-defined]
            if m.company.id == company_id
        ]
        active = any(m.member_status == "active" for m in rows)
        return EffectivePermissions(
            is_company_manager=active and any(m.is_company_manager for m in rows),
            grants=tuple(_EFFECTIVE["grants"]) if active else (),  # type: ignore[arg-type]
            access_enabled=active,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


def _make_app(  # noqa: PLR0913 — keyword-only stub-injection helper
    *,
    role: str = "user",
    user_id: str = "user-1",
    email: str = "u@x.io",
    memberships: list[_MembershipView] | None = None,
    add_member_return: _AddMemberResp | None = None,
    add_member_exc: BaseException | None = None,
    get_by_email_return: _GetByEmailResp | None = None,
    create_user_return: _CreateUserResp | None = None,
    create_user_exc: BaseException | None = None,
    members: list[_Member] | None = None,
    batch_users: list[_UserInfo] | None = None,
    remove_member_exc: BaseException | None = None,
    roles: list[_Role] | None = None,
    role_members: dict[str, list[str]] | None = None,
    companies: list[_Company] | None = None,
    get_user_return: _GetUserResp | None = None,
    update_member_return: _AddMemberResp | None = None,
    update_member_exc: BaseException | None = None,
    search_users: list[_UserInfo] | None = None,
    projects: list[_Project] | None = None,
    set_password_return: _SetPwResp | None = None,
    grants: tuple[Grant, ...] = (),
    memberships_of: dict[str, list[_MembershipView]] | None = None,
) -> tuple[FastAPI, MagicMock]:
    _EFFECTIVE["memberships"] = memberships or []
    _EFFECTIVE["grants"] = grants
    app = FastAPI()
    pool = MagicMock()
    pool.authz = MagicMock()
    # `ListCompaniesForUser` answers for the user it is asked about: the caller gets the declared
    # memberships; anyone else gets `memberships_of[user]`, or — undeclared — the companies whose
    # member list (`members`) names them, which is what authz would derive from the same rows.
    def _companies_for_user(req: object) -> _ListForUserResp:
        asked = getattr(req, "user_id", "")
        if asked == user_id:
            return _ListForUserResp(memberships or [])
        if memberships_of is not None and asked in memberships_of:
            return _ListForUserResp(memberships_of[asked])
        return _ListForUserResp([
            _MembershipView(
                company=_Company(id=m.company_id),
                is_company_manager=m.is_company_manager,
                member_status=m.status,
            )
            for m in members or []
            if m.user_id == asked
        ])

    pool.authz.list_companies_for_user = AsyncMock(side_effect=_companies_for_user)
    pool.authz.add_company_member = AsyncMock(
        return_value=add_member_return or _AddMemberResp(),
        side_effect=add_member_exc,
    )
    pool.state = MagicMock()
    pool.state.get_user_by_email = AsyncMock(
        return_value=get_by_email_return or _GetByEmailResp(),
    )
    pool.state.create_user = AsyncMock(
        return_value=create_user_return or _CreateUserResp(),
        side_effect=create_user_exc,
    )
    pool.authz.list_company_members = AsyncMock(
        return_value=_ListMembersResp(members or []),
    )
    pool.authz.remove_company_member = AsyncMock(
        return_value=_AddMemberResp(), side_effect=remove_member_exc,
    )
    pool.state.batch_get_users = AsyncMock(
        return_value=_BatchUsersResp(batch_users or []),
    )
    # Role enrichment (list_members) + composite add + inline mutations.
    pool.authz.list_roles = AsyncMock(return_value=_ListRolesResp(roles or []))
    _rm = role_members or {}

    async def _list_role_members(req: object) -> _RoleMembersResp:
        return _RoleMembersResp(_rm.get(getattr(req, "role_id", ""), []))

    pool.authz.list_role_members = AsyncMock(side_effect=_list_role_members)
    pool.authz.assign_role = AsyncMock(return_value=MagicMock())
    pool.authz.list_companies = AsyncMock(
        return_value=_ListCompaniesResp(companies or []),
    )
    pool.authz.update_company_member = AsyncMock(
        return_value=update_member_return or _AddMemberResp(),
        side_effect=update_member_exc,
    )
    pool.state.get_user = AsyncMock(return_value=get_user_return or _GetUserResp())
    pool.state.update_user = AsyncMock(return_value=MagicMock())
    pool.state.list_users = AsyncMock(return_value=_ListUsersResp(search_users or []))
    pool.state.list_projects = AsyncMock(return_value=_ProjectsResp(projects or []))
    pool.state.admin_set_password = AsyncMock(
        return_value=set_password_return or _SetPwResp(),
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request.state.user_id = user_id
        request.state.user_role = role
        request.state.user_email = email
        request.state.company_id = ""
        return await call_next(request)

    app.include_router(router)
    return app, pool


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_list_my_companies() -> None:
    memb = [_MembershipView(company=_Company(id="c-1", name="Acme"), is_company_manager=True)]
    app, _ = _make_app(memberships=memb)
    async with _client(app) as c:
        r = await c.get("/api/v1/companies")
    assert r.status_code == 200
    body = r.json()
    assert body["companies"][0]["id"] == "c-1"
    assert body["companies"][0]["is_company_manager"] is True


@pytest.mark.asyncio
async def test_switch_to_member_company() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"))]
    app, _ = _make_app(memberships=memb)
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/switch", json={"company_id": "c-1"})
    assert r.status_code == 200
    assert r.json()["company_id"] == "c-1"
    assert r.json()["access_token"]


@pytest.mark.asyncio
async def test_switch_to_non_member_forbidden() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"))]
    app, _ = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/switch", json={"company_id": "c-x"})
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_switch_admin_to_any_company() -> None:
    app, _ = _make_app(role="admin", memberships=[])
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/switch", json={"company_id": "c-any"})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_switch_persists_the_choice() -> None:
    """Without this the switch lasts one access-token TTL: the next refresh
    re-resolves from memberships and silently moves the user back."""
    memb = [_MembershipView(company=_Company(id="c-1"))]
    app, pool = _make_app(memberships=memb)
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/switch", json={"company_id": "c-1"})
    assert r.status_code == 200
    pool.state.update_user.assert_awaited_once()
    req = pool.state.update_user.await_args.args[0]
    assert req.id == "user-1"
    # A patch, not a replacement — state-service merges it, so draft_mode and
    # anything else already in the blob survive.
    assert json.loads(req.settings_json) == {"active_company_id": "c-1"}


@pytest.mark.asyncio
async def test_a_rejected_switch_persists_nothing() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"))]
    app, pool = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/switch", json={"company_id": "c-x"})
    assert r.status_code == 403
    pool.state.update_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_switch_succeeds_even_if_the_preference_cannot_be_stored() -> None:
    """The token is already minted and the switch already authorised; a failed
    settings write costs persistence across the TTL, not this switch."""
    memb = [_MembershipView(company=_Company(id="c-1"))]
    app, pool = _make_app(memberships=memb)
    pool.state.update_user = AsyncMock(
        side_effect=GRPCError(GRPCStatus.UNAVAILABLE, "state-service down"),
    )
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/switch", json={"company_id": "c-1"})
    assert r.status_code == 200
    assert r.json()["company_id"] == "c-1"


@pytest.mark.asyncio
async def test_add_member_links_existing_user() -> None:
    app, pool = _make_app(
        role="admin",
        get_by_email_return=_GetByEmailResp(found=True, user=_UserInfo(id="u-9", email="e@x.io")),
        add_member_return=_AddMemberResp(_Member(user_id="u-9", company_id="c-1", status="active")),
    )
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/c-1/members", json={"email": "e@x.io"})
    assert r.status_code == 201
    assert r.json()["user_id"] == "u-9"
    pool.state.create_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_member_creates_new_user_with_password() -> None:
    app, pool = _make_app(
        role="admin",
        get_by_email_return=_GetByEmailResp(found=False),
        create_user_return=_CreateUserResp(_UserInfo(id="u-new", email="n@x.io")),
        add_member_return=_AddMemberResp(_Member(user_id="u-new", company_id="c-1", status="active")),
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members",
            json={"email": "n@x.io", "password": "pw12345678"},
        )
    assert r.status_code == 201
    pool.state.create_user.assert_awaited_once()


@pytest.mark.asyncio
async def test_add_member_new_user_without_password_400() -> None:
    app, _ = _make_app(role="admin", get_by_email_return=_GetByEmailResp(found=False))
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/c-1/members", json={"email": "n@x.io"})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_add_member_non_manager_forbidden() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=False)]
    app, _ = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/c-1/members", json={"email": "e@x.io"})
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_add_member_manager_allowed() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=True)]
    app, _ = _make_app(
        role="user",
        memberships=memb,
        get_by_email_return=_GetByEmailResp(found=True, user=_UserInfo(id="u-9")),
        add_member_return=_AddMemberResp(_Member(user_id="u-9", company_id="c-1", status="active")),
    )
    async with _client(app) as c:
        r = await c.post("/api/v1/companies/c-1/members", json={"email": "e@x.io"})
    assert r.status_code == 201


@pytest.mark.asyncio
async def test_list_members_resolves_user_details_and_roles() -> None:
    app, pool = _make_app(
        role="admin",
        members=[
            _Member(user_id="u-1", company_id="c-1", is_company_manager=True),
            _Member(user_id="u-2", company_id="c-1", status="suspended"),
        ],
        batch_users=[
            _UserInfo(id="u-1", email="a@x.io", name="Alice"),
            _UserInfo(id="u-2", email="b@x.io", name="Bob"),
        ],
        roles=[_Role(id="r-1", name="Reviewer")],
        role_members={"r-1": ["u-1"]},
    )
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/members")
    assert r.status_code == 200
    members = r.json()["members"]
    assert members[0] == {
        "user_id": "u-1", "email": "a@x.io", "name": "Alice",
        "is_company_manager": True, "status": "active",
        "roles": [{"id": "r-1", "name": "Reviewer"}],
    }
    assert members[1]["email"] == "b@x.io"
    assert members[1]["status"] == "suspended"
    assert members[1]["roles"] == []
    # One batch lookup, not one call per member.
    pool.state.batch_get_users.assert_awaited_once()


@pytest.mark.asyncio
async def test_list_members_empty_skips_batch_lookup() -> None:
    app, pool = _make_app(role="admin", members=[])
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/members")
    assert r.status_code == 200
    assert r.json()["members"] == []
    pool.state.batch_get_users.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_members_non_manager_forbidden() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=False)]
    app, pool = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/members")
    assert r.status_code == 403
    pool.authz.list_company_members.assert_not_awaited()


@pytest.mark.asyncio
async def test_remove_member_as_admin() -> None:
    app, pool = _make_app(role="admin")
    async with _client(app) as c:
        r = await c.delete("/api/v1/companies/c-1/members/u-9")
    assert r.status_code == 204
    pool.authz.remove_company_member.assert_awaited_once()


@pytest.mark.asyncio
async def test_remove_member_non_manager_forbidden() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=False)]
    app, pool = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.delete("/api/v1/companies/c-1/members/u-9")
    assert r.status_code == 403
    pool.authz.remove_company_member.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_my_companies_admin_returns_all() -> None:
    app, pool = _make_app(
        role="admin",
        companies=[_Company(id="c-1", name="Acme"), _Company(id="c-2", name="Beta")],
    )
    async with _client(app) as c:
        r = await c.get("/api/v1/companies")
    assert r.status_code == 200
    ids = [c["id"] for c in r.json()["companies"]]
    assert ids == ["c-1", "c-2"]
    pool.authz.list_companies.assert_awaited_once()
    # Admin path does not consult per-user memberships.
    pool.authz.list_companies_for_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_member_assigns_valid_roles_only() -> None:
    app, pool = _make_app(
        role="admin",
        get_by_email_return=_GetByEmailResp(found=True, user=_UserInfo(id="u-9", email="e@x.io")),
        add_member_return=_AddMemberResp(_Member(user_id="u-9", company_id="c-1", status="active")),
        roles=[_Role(id="r-1", name="Reviewer"), _Role(id="r-2", name="Auditor")],
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members",
            json={"email": "e@x.io", "role_ids": ["r-1", "r-bogus"]},
        )
    assert r.status_code == 201
    # Only the valid company role is assigned; the bogus id is ignored.
    pool.authz.assign_role.assert_awaited_once()
    assigned = pool.authz.assign_role.await_args.args[0]
    assert assigned.role_id == "r-1"
    assert assigned.user_id == "u-9"


@pytest.mark.asyncio
async def test_update_member_manager_toggle() -> None:
    app, pool = _make_app(
        role="admin",
        update_member_return=_AddMemberResp(
            _Member(user_id="u-9", company_id="c-1", is_company_manager=True, status="active"),
        ),
    )
    async with _client(app) as c:
        r = await c.patch(
            "/api/v1/companies/c-1/members/u-9",
            json={"is_company_manager": True},
        )
    assert r.status_code == 200
    assert r.json()["is_company_manager"] is True
    pool.authz.update_company_member.assert_awaited_once()


@pytest.mark.asyncio
async def test_user_search_filters_by_term() -> None:
    app, _ = _make_app(
        role="admin",
        search_users=[
            _UserInfo(id="u-1", email="alice@x.io", name="Alice"),
            _UserInfo(id="u-2", email="bob@x.io", name="Bob"),
        ],
    )
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/user-search", params={"q": "bob"})
    assert r.status_code == 200
    users = r.json()["users"]
    assert len(users) == 1
    assert users[0]["email"] == "bob@x.io"


@pytest.mark.asyncio
async def test_user_search_excludes_existing_members() -> None:
    app, _ = _make_app(
        role="admin",
        search_users=[
            _UserInfo(id="u-1", email="alice@x.io", name="Alice"),
            _UserInfo(id="u-2", email="bob@x.io", name="Bob"),
        ],
        members=[_Member(user_id="u-1", company_id="c-1")],
    )
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/user-search", params={"q": ""})
    assert r.status_code == 200
    # Alice is already a member → excluded; only Bob is offered.
    assert [u["id"] for u in r.json()["users"]] == ["u-2"]


@pytest.mark.asyncio
async def test_user_search_non_manager_forbidden() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=False)]
    app, pool = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/user-search", params={"q": "x"})
    assert r.status_code == 403
    pool.state.list_users.assert_not_awaited()


# --- Company projects table + admin password reset (ADR-041 phase 6.2 / phase 9) ---


@pytest.mark.asyncio
async def test_list_company_projects_manager() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=True)]
    app, _ = _make_app(
        role="user", memberships=memb,
        projects=[_Project(id="p-1", name="Billing"), _Project(id="p-2", name="CRM")],
    )
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/projects")
    assert r.status_code == 200
    assert [p["id"] for p in r.json()["projects"]] == ["p-1", "p-2"]


@pytest.mark.asyncio
async def test_list_company_projects_non_manager_forbidden() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=False)]
    app, pool = _make_app(role="user", memberships=memb)
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/projects")
    assert r.status_code == 403
    pool.state.list_projects.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_member_password_success() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=True)]
    app, pool = _make_app(
        role="user", memberships=memb,
        members=[_Member(user_id="u-2", company_id="c-1")],
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members/u-2/set-password",
            json={"new_password": "brand-new-secret"},
        )
    assert r.status_code == 204
    sent = pool.state.admin_set_password.await_args.args[0]
    assert sent.user_id == "u-2"
    assert sent.new_password == "brand-new-secret"


@pytest.mark.asyncio
async def test_set_member_password_not_a_member_404() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=True)]
    app, pool = _make_app(
        role="user", memberships=memb,
        members=[_Member(user_id="u-2", company_id="c-1")],
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members/stranger/set-password",
            json={"new_password": "brand-new-secret"},
        )
    assert r.status_code == 404
    pool.state.admin_set_password.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_member_password_too_short_maps_400() -> None:
    memb = [_MembershipView(company=_Company(id="c-1"), is_company_manager=True)]
    app, _ = _make_app(
        role="user", memberships=memb,
        members=[_Member(user_id="u-2", company_id="c-1")],
        set_password_return=_SetPwResp(success=False, error_detail="too short"),
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members/u-2/set-password",
            json={"new_password": "x"},
        )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# settings:user_management — administering a company without managing it (ADR-120)
# ---------------------------------------------------------------------------


def _user_management(action: str) -> Grant:
    return Grant(
        resource_type="settings", scope_id="", feature="user_management", action=action, effect=1,
    )


def _member_of(company_id: str, *, manager: bool = False, status: str = "active") -> _MembershipView:
    return _MembershipView(company=_Company(id=company_id), is_company_manager=manager, member_status=status)


@pytest.mark.asyncio
async def test_a_viewer_reads_the_members_and_projects_and_changes_nothing() -> None:
    app, pool = _make_app(memberships=[_member_of("c-1")], grants=(_user_management("view"),))
    async with _client(app) as c:
        assert (await c.get("/api/v1/companies/c-1/members")).status_code == 200
        assert (await c.get("/api/v1/companies/c-1/projects")).status_code == 200
        writes = [
            await c.post("/api/v1/companies/c-1/members", json={"email": "e@x.io"}),
            await c.delete("/api/v1/companies/c-1/members/u-9"),
            await c.patch("/api/v1/companies/c-1/members/u-9", json={"status": "suspended"}),
            await c.post("/api/v1/companies/c-1/members/u-9/set-password", json={"new_password": "long-enough-1"}),
            await c.get("/api/v1/companies/c-1/user-search", params={"q": "e"}),
        ]
    assert [r.status_code for r in writes] == [403] * 5
    pool.authz.add_company_member.assert_not_awaited()
    pool.authz.remove_company_member.assert_not_awaited()
    pool.authz.update_company_member.assert_not_awaited()
    pool.state.admin_set_password.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_editor_administers_the_members() -> None:
    app, pool = _make_app(
        memberships=[_member_of("c-1")],
        grants=(_user_management("edit"),),
        get_by_email_return=_GetByEmailResp(found=True, user=_UserInfo(id="u-9")),
        add_member_return=_AddMemberResp(_Member(user_id="u-9", company_id="c-1", status="active")),
        members=[_Member(user_id="u-9", company_id="c-1")],
    )
    async with _client(app) as c:
        added = await c.post("/api/v1/companies/c-1/members", json={"email": "e@x.io"})
        suspended = await c.patch("/api/v1/companies/c-1/members/u-9", json={"status": "suspended"})
        reset = await c.post(
            "/api/v1/companies/c-1/members/u-9/set-password", json={"new_password": "long-enough-1"},
        )
        removed = await c.delete("/api/v1/companies/c-1/members/u-9")
    assert [added.status_code, suspended.status_code, reset.status_code, removed.status_code] == [
        201, 200, 204, 204,
    ]


@pytest.mark.asyncio
async def test_the_manager_flag_stays_with_managers() -> None:
    """Administering members is delegable; making someone a manager is not — that would let
    the delegate appoint themselves out of every limit the grant sets."""
    app, pool = _make_app(memberships=[_member_of("c-1")], grants=(_user_management("edit"),))
    async with _client(app) as c:
        r = await c.patch("/api/v1/companies/c-1/members/u-9", json={"is_company_manager": True})
    assert r.status_code == 403
    pool.authz.update_company_member.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_grant_counts_in_the_company_it_was_given_in() -> None:
    """The check is made in the TARGET company, not the caller's active one."""
    app, pool = _make_app(
        memberships=[_member_of("c-1"), _member_of("c-2")],
        grants=(_user_management("view"),),
    )
    _EFFECTIVE["grants"] = ()  # a member of both, holding the grant in neither but …

    async def _eff(_pool: object, _uid: str, company_id: str) -> EffectivePermissions:
        held = (_user_management("view"),) if company_id == "c-2" else ()
        return EffectivePermissions(is_company_manager=False, grants=held, access_enabled=True)

    import pytest as _pytest  # noqa: PLC0415 — local monkeypatch for this one case

    with _pytest.MonkeyPatch.context() as mp:
        mp.setattr(permission_cache, "get_effective", _eff)
        async with _client(app) as c:
            assert (await c.get("/api/v1/companies/c-2/members")).status_code == 200
            assert (await c.get("/api/v1/companies/c-1/members")).status_code == 403


@pytest.mark.asyncio
async def test_a_suspended_manager_administers_nothing() -> None:
    """A frozen membership freezes the manager's reach too — the rule every other gate already
    applied, and this router did not: it read the manager flag off the membership list and
    never looked at the membership's status."""
    app, pool = _make_app(memberships=[_member_of("c-1", manager=True, status="suspended")])
    async with _client(app) as c:
        r = await c.get("/api/v1/companies/c-1/members")
    assert r.status_code == 403
    pool.authz.list_company_members.assert_not_awaited()


# ---------------------------------------------------------------------------
# A delegate administers members, not managers; a password is the account's (ADR-120)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_delegate_cannot_add_a_manager() -> None:
    """The flag a PATCH keeps with managers must not be reachable through the POST beside it."""
    app, pool = _make_app(
        memberships=[_member_of("c-1")],
        grants=(_user_management("edit"),),
        get_by_email_return=_GetByEmailResp(found=True, user=_UserInfo(id="u-9")),
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members", json={"email": "e@x.io", "is_company_manager": True},
        )
    assert r.status_code == 403
    pool.authz.add_company_member.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_manager_may_add_a_manager() -> None:
    """Control for the test above: the flag is a manager's to hand out."""
    app, pool = _make_app(
        memberships=[_member_of("c-1", manager=True)],
        get_by_email_return=_GetByEmailResp(found=True, user=_UserInfo(id="u-9")),
        add_member_return=_AddMemberResp(
            _Member(user_id="u-9", company_id="c-1", is_company_manager=True),
        ),
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members", json={"email": "e@x.io", "is_company_manager": True},
        )
    assert r.status_code == 201
    assert pool.authz.add_company_member.await_args.args[0].is_company_manager is True


_MANAGER = _Member(user_id="u-mgr", company_id="c-1", is_company_manager=True)


@pytest.mark.asyncio
async def test_a_delegate_does_not_act_on_a_manager() -> None:
    """Suspending, removing or re-keying a manager would take the company from the people who
    delegated — a password reset hands over the manager's account outright."""
    app, pool = _make_app(
        memberships=[_member_of("c-1")], grants=(_user_management("edit"),), members=[_MANAGER],
    )
    async with _client(app) as c:
        codes = [
            (await c.patch("/api/v1/companies/c-1/members/u-mgr", json={"status": "suspended"})).status_code,
            (await c.delete("/api/v1/companies/c-1/members/u-mgr")).status_code,
            (await c.post(
                "/api/v1/companies/c-1/members/u-mgr/set-password", json={"new_password": "long-enough-1"},
            )).status_code,
        ]
    assert codes == [403, 403, 403]
    pool.authz.update_company_member.assert_not_awaited()
    pool.authz.remove_company_member.assert_not_awaited()
    pool.state.admin_set_password.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_manager_acts_on_another_manager() -> None:
    """Control: within the company a manager is the top, and may act on a peer."""
    app, pool = _make_app(memberships=[_member_of("c-1", manager=True)], members=[_MANAGER])
    async with _client(app) as c:
        suspended = await c.patch("/api/v1/companies/c-1/members/u-mgr", json={"status": "suspended"})
        reset = await c.post(
            "/api/v1/companies/c-1/members/u-mgr/set-password", json={"new_password": "long-enough-1"},
        )
        removed = await c.delete("/api/v1/companies/c-1/members/u-mgr")
    assert [suspended.status_code, reset.status_code, removed.status_code] == [200, 204, 204]


@pytest.mark.asyncio
async def test_a_password_shared_with_another_company_is_reset_only_by_a_platform_admin() -> None:
    """The password is the account's. A manager of c-1 re-keying a member who also belongs to
    c-2 would log in as them in c-2 — a company it has no authority over."""
    both = {"u-2": [_member_of("c-1"), _member_of("c-2", manager=True)]}
    member = [_Member(user_id="u-2", company_id="c-1")]
    app, pool = _make_app(
        memberships=[_member_of("c-1", manager=True)], members=member, memberships_of=both,
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members/u-2/set-password", json={"new_password": "long-enough-1"},
        )
    assert r.status_code == 403
    assert "another company" in r.json()["detail"]
    pool.state.admin_set_password.assert_not_awaited()

    admin_app, admin_pool = _make_app(role="admin", members=member, memberships_of=both)
    async with _client(admin_app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members/u-2/set-password", json={"new_password": "long-enough-1"},
        )
    assert r.status_code == 204
    admin_pool.state.admin_set_password.assert_awaited()


@pytest.mark.asyncio
async def test_a_platform_admins_password_is_not_reset_from_a_company() -> None:
    """A platform admin who is also a member of a company is still the platform's admin: a
    company manager who could re-key that account would own the platform."""
    app, pool = _make_app(
        memberships=[_member_of("c-1", manager=True)],
        members=[_Member(user_id="u-root", company_id="c-1")],
        get_user_return=_GetUserResp(_UserDetail(id="u-root", role="admin")),
    )
    async with _client(app) as c:
        r = await c.post(
            "/api/v1/companies/c-1/members/u-root/set-password", json={"new_password": "long-enough-1"},
        )
    assert r.status_code == 403
    pool.state.admin_set_password.assert_not_awaited()


# ---------------------------------------------------------------------------
# A member's context-delivery limits (ADR-149): whoever administers the members may read them,
# an editor may change them — except a manager's (a manager's) and a platform admin's (theirs).
# ---------------------------------------------------------------------------

_LIMITS_PATH = "/api/v1/companies/c-1/members/u-2/context-delivery"
#: Stands in for the route's answer, so it carries every key that answer has — held to the
#: response model by `test_the_limits_fixture_is_the_answer_the_route_gives`.
_SOME_LIMITS: dict[str, int | None] = {
    "rules_per_prompt": 2000, "rulebook_at_start": 0, "file_conventions": None,
    "file_knowledge": 4000, "session_total": 60000, "knowledge_redelivery_minutes": 30,
}


def test_the_limits_fixture_is_the_answer_the_route_gives() -> None:
    """The fixture was written when the answer had five keys; the sixth (ADR-157) then broke the
    round-trip tests below with a dict diff that named neither the key nor the cause. The key set
    comes from the producer, so the next one fails HERE, by name."""
    assert set(_SOME_LIMITS) == set(ContextDeliveryLimits.model_fields), (
        "the fixture and the route's response model disagree on the keys: "
        f"{sorted(set(_SOME_LIMITS) ^ set(ContextDeliveryLimits.model_fields))}"
    )


def _stored(limits: dict[str, int | None], *, role: str = "user") -> _GetUserResp:
    """A user row as state-service returns it: the limits beside another preference."""
    return _GetUserResp(_UserDetail(
        id="u-2", role=role,
        settings_json=json.dumps({"draft_mode": True, "context_delivery": limits}),
    ))


@pytest.mark.asyncio
async def test_a_viewer_reads_a_member_s_limits_and_cannot_change_them() -> None:
    app, pool = _make_app(
        memberships=[_member_of("c-1")], grants=(_user_management("view"),),
        members=[_Member(user_id="u-2", company_id="c-1")], get_user_return=_stored(_SOME_LIMITS),
    )
    async with _client(app) as c:
        got = await c.get(_LIMITS_PATH)
        put = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert got.status_code == 200
    assert got.json() == _SOME_LIMITS
    assert put.status_code == 403
    pool.state.update_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_editor_sets_a_member_s_limits_and_only_them() -> None:
    app, pool = _make_app(
        memberships=[_member_of("c-1")], grants=(_user_management("edit"),),
        members=[_Member(user_id="u-2", company_id="c-1")], get_user_return=_stored({}),
    )
    async with _client(app) as c:
        put = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert put.status_code == 200
    assert put.json() == _SOME_LIMITS
    sent = pool.state.update_user.await_args.args[0]
    assert sent.id == "u-2"
    # One key, so state-service's top-level merge keeps every other preference (draft mode, the
    # active company) exactly as it was.
    assert json.loads(sent.settings_json) == {"context_delivery": _SOME_LIMITS}


# Each app is built right before its own requests: `_make_app` installs the caller's effective
# permissions module-wide, so a second app built early would answer for the first one's caller.


@pytest.mark.asyncio
async def test_a_manager_s_limits_are_changed_by_a_manager() -> None:
    members = [_Member(user_id="u-2", company_id="c-1", is_company_manager=True)]
    delegate, delegate_pool = _make_app(
        memberships=[_member_of("c-1")],
        grants=(_user_management("view"), _user_management("edit")),
        members=members, get_user_return=_stored({}),
    )
    async with _client(delegate) as c:
        # Control: the same delegate may read them — the refusal below is about the manager.
        read = await c.get(_LIMITS_PATH)
        refused = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert read.status_code == 200
    assert refused.status_code == 403
    assert "manager" in refused.json()["detail"]
    delegate_pool.state.update_user.assert_not_awaited()

    manager, manager_pool = _make_app(
        memberships=[_member_of("c-1", manager=True)], members=members,
        get_user_return=_stored({}),
    )
    async with _client(manager) as c:
        allowed = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert allowed.status_code == 200
    manager_pool.state.update_user.assert_awaited()


@pytest.mark.asyncio
async def test_a_platform_admin_s_limits_are_changed_by_a_platform_admin() -> None:
    members = [_Member(user_id="u-2", company_id="c-1")]
    manager, manager_pool = _make_app(
        memberships=[_member_of("c-1", manager=True)], members=members,
        get_user_return=_stored({}, role="admin"),
    )
    async with _client(manager) as c:
        # Control: this manager administers the company — the refusal is about the account.
        read = await c.get(_LIMITS_PATH)
        refused = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert read.status_code == 200
    assert refused.status_code == 403
    assert "platform admin" in refused.json()["detail"]
    manager_pool.state.update_user.assert_not_awaited()

    admin, admin_pool = _make_app(
        role="admin", members=members, get_user_return=_stored({}, role="admin"),
    )
    async with _client(admin) as c:
        allowed = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert allowed.status_code == 200
    admin_pool.state.update_user.assert_awaited()


@pytest.mark.asyncio
async def test_someone_outside_the_company_is_not_found() -> None:
    app, pool = _make_app(
        memberships=[_member_of("c-1", manager=True)],
        members=[_Member(user_id="u-9", company_id="c-1")], get_user_return=_stored(_SOME_LIMITS),
    )
    async with _client(app) as c:
        got = await c.get(_LIMITS_PATH)
        put = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert (got.status_code, put.status_code) == (404, 404)
    pool.state.get_user.assert_not_awaited()
    pool.state.update_user.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_member_without_the_grant_is_refused() -> None:
    app, pool = _make_app(
        memberships=[_member_of("c-1")],
        members=[_Member(user_id="u-2", company_id="c-1")], get_user_return=_stored(_SOME_LIMITS),
    )
    async with _client(app) as c:
        got = await c.get(_LIMITS_PATH)
        put = await c.put(_LIMITS_PATH, json=_SOME_LIMITS)
    assert (got.status_code, put.status_code) == (403, 403)
    pool.state.get_user.assert_not_awaited()
    pool.state.update_user.assert_not_awaited()
