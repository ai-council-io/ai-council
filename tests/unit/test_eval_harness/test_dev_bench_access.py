"""The bench user of measurement B: one account of the stand that sees the bench copy and nothing else.

The services are doubles that answer with the REAL wire messages (`ai_council_proto`) and keep what was
written, so a second run meets the first run's rows exactly as the services would hand them back. Whether a
role tied to a project really hides every other project is the gateway's decision (ADR-045); it is checked
against the live stand by `check.sh --council`, not here.
"""

from __future__ import annotations

import json
import stat
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.dev_bench import bench_access
from ai_council_eval.dev_bench.bench_access import BENCH_EMAIL, AccessStubs, grant_access
from ai_council_eval.dev_bench.project_copy import COPY_MARK, CopyRefusedError
from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberResponse,
    AssignRoleResponse,
    CompanyMember,
    CreateRoleResponse,
    ListCompanyMembersResponse,
    ListPermissionsResponse,
    ListRolesResponse,
    ListUserRolesResponse,
    Permission,
    Role,
    SetPermissionResponse,
    UnassignRoleResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ApiKeyInfo,
    CreateApiKeyResponse,
    CreateUserResponse,
    GetProjectResponse,
    GetUserByEmailResponse,
    ListApiKeysResponse,
    Project,
    RevokeApiKeyResponse,
    UserInfo,
)
from grpclib import GRPCError
from grpclib.const import Status

COPY = "33333333-3333-4333-8333-333333333333"
OTHER = "44444444-4444-4444-8444-444444444444"
COMPANY = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
FULL_ACCESS_ID = "f0f0f0f0-f0f0-4f0f-8f0f-f0f0f0f0f0f0"


def _project(project_id: str = COPY, *, marked: bool = True) -> Project:
    settings: dict[str, Any] = {"scheduled_analysis": {"enabled": False}}
    if marked:
        settings[COPY_MARK] = {"source_project_id": OTHER}
    return Project(id=project_id, name="keycloak-bench-b", company_id=COMPANY, owner_id="owner",
                   settings_json=json.dumps(settings))


#: The company's Full Access role as authz-service seeds it: project features AND settings. Only the
#: project features belong on a role tied to one project.
FULL_ACCESS_GRANTS = [
    Permission(id="p1", role_id=FULL_ACCESS_ID, resource_type="project_feature", scope_id="*",
               feature="knowledge", action="edit", effect=1),
    Permission(id="p2", role_id=FULL_ACCESS_ID, resource_type="project_feature", scope_id="*",
               feature="code", action="view", effect=1),
    Permission(id="p3", role_id=FULL_ACCESS_ID, resource_type="settings", scope_id="",
               feature="user_management", action="edit", effect=1),
]


class State:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.users: dict[str, UserInfo] = {}
        self.created_users: list[Any] = []
        self.keys: dict[str, ApiKeyInfo] = {}
        self.minted: list[Any] = []

    async def get_project(self, request: Any) -> GetProjectResponse:  # noqa: ANN401
        return GetProjectResponse(project=self.project)

    async def get_user_by_email(self, request: Any) -> GetUserByEmailResponse:  # noqa: ANN401
        user = self.users.get(request.email)
        return GetUserByEmailResponse(found=user is not None, user=user or UserInfo())

    async def create_user(self, request: Any) -> CreateUserResponse:  # noqa: ANN401
        self.created_users.append(request)
        user = UserInfo(id=str(uuid.uuid4()), email=request.email, name=request.name, is_active=True,
                        role=request.role or "user")
        self.users[request.email] = user
        return CreateUserResponse(user=user)

    async def list_api_keys(self, request: Any) -> ListApiKeysResponse:  # noqa: ANN401
        return ListApiKeysResponse(keys=list(self.keys.values()))

    async def revoke_api_key(self, request: Any) -> RevokeApiKeyResponse:  # noqa: ANN401
        # As state-service: a revoke names the key's owner, or it is refused before the store.
        if not request.user_id:
            raise GRPCError(Status.INVALID_ARGUMENT, "revoke_api_key needs the key's owner (user_id)")
        key = self.keys[request.key_id]
        self.keys[request.key_id] = ApiKeyInfo(id=key.id, name=key.name, key_prefix=key.key_prefix,
                                               is_active=False, company_id=key.company_id)
        return RevokeApiKeyResponse()

    async def create_api_key(self, request: Any) -> CreateApiKeyResponse:  # noqa: ANN401
        self.minted.append(request)
        key = ApiKeyInfo(id=str(uuid.uuid4()), name=request.name, key_prefix="aic_tes", is_active=True,
                         company_id=request.company_id)
        self.keys[key.id] = key
        return CreateApiKeyResponse(key=key, raw_key=f"aic_test_{len(self.minted)}")

    def active_keys(self) -> list[ApiKeyInfo]:
        return [k for k in self.keys.values() if k.is_active]


class Authz:
    def __init__(self, *, full_access: bool = True) -> None:
        self.members: list[CompanyMember] = []
        self.roles: list[Role] = []
        if full_access:
            self.roles.append(Role(id=FULL_ACCESS_ID, company_id=COMPANY, name="Full Access", is_system=True))
        self.permissions: dict[str, list[Permission]] = {FULL_ACCESS_ID: list(FULL_ACCESS_GRANTS)}
        self.user_roles: dict[str, list[str]] = {}
        self.created_roles: list[Any] = []

    async def list_company_members(self, request: Any) -> ListCompanyMembersResponse:  # noqa: ANN401
        return ListCompanyMembersResponse(members=[m for m in self.members if m.company_id == request.company_id])

    async def add_company_member(self, request: Any) -> AddCompanyMemberResponse:  # noqa: ANN401
        member = CompanyMember(id=str(uuid.uuid4()), company_id=request.company_id, user_id=request.user_id,
                               is_company_manager=request.is_company_manager, status="active")
        self.members.append(member)
        return AddCompanyMemberResponse(member=member)

    async def list_roles(self, request: Any) -> ListRolesResponse:  # noqa: ANN401
        return ListRolesResponse(roles=[r for r in self.roles if r.company_id == request.company_id])

    async def create_role(self, request: Any) -> CreateRoleResponse:  # noqa: ANN401
        self.created_roles.append(request)
        role = Role(id=str(uuid.uuid4()), company_id=request.company_id, name=request.name,
                    description=request.description, project_id=request.project_id)
        self.roles.append(role)
        return CreateRoleResponse(role=role)

    async def list_permissions(self, request: Any) -> ListPermissionsResponse:  # noqa: ANN401
        return ListPermissionsResponse(permissions=self.permissions.get(request.role_id, []))

    async def set_permission(self, request: Any) -> SetPermissionResponse:  # noqa: ANN401
        held = self.permissions.setdefault(request.role_id, [])
        key = (request.resource_type, request.scope_id, request.feature, request.action)
        held[:] = [p for p in held if (p.resource_type, p.scope_id, p.feature, p.action) != key]
        permission = Permission(id=str(uuid.uuid4()), role_id=request.role_id, resource_type=request.resource_type,
                                scope_id=request.scope_id, feature=request.feature, action=request.action,
                                effect=request.effect)
        held.append(permission)
        return SetPermissionResponse(permission=permission)

    async def list_user_roles(self, request: Any) -> ListUserRolesResponse:  # noqa: ANN401
        return ListUserRolesResponse(role_ids=list(self.user_roles.get(request.user_id, [])))

    async def assign_role(self, request: Any) -> AssignRoleResponse:  # noqa: ANN401
        self.user_roles.setdefault(request.user_id, []).append(request.role_id)
        return AssignRoleResponse()

    async def unassign_role(self, request: Any) -> UnassignRoleResponse:  # noqa: ANN401
        held = self.user_roles.get(request.user_id, [])
        removed = request.role_id in held
        self.user_roles[request.user_id] = [r for r in held if r != request.role_id]
        return UnassignRoleResponse(removed=removed)


def _stubs(project: Project | None = None, authz: Authz | None = None) -> tuple[AccessStubs, State, Authz]:
    state, authz = State(project or _project()), authz or Authz()
    return AccessStubs(state=state, authz=authz), state, authz


def _user_id(state: State) -> str:
    return state.users[BENCH_EMAIL].id


class TestTheFirstRun:
    async def test_the_user_is_an_ordinary_member_of_the_copys_company(self, tmp_path: Path) -> None:
        stubs, state, authz = _stubs()
        await grant_access(stubs, COPY, tmp_path / "bench.key")
        (created,) = state.created_users
        assert created.email == BENCH_EMAIL and created.role == "user"
        # A password nobody holds: the key is the only way in, and it is the one thing written down.
        assert len(created.password) >= 32
        (member,) = authz.members
        assert (member.company_id, member.user_id, member.is_company_manager) == (COMPANY, _user_id(state), False)

    async def test_the_role_is_tied_to_the_copy_and_holds_the_full_access_project_grants(self, tmp_path: Path) -> None:
        stubs, state, authz = _stubs()
        access = await grant_access(stubs, COPY, tmp_path / "bench.key")
        (request,) = authz.created_roles
        assert (request.company_id, request.project_id) == (COMPANY, COPY)
        held = {(p.resource_type, p.scope_id, p.feature, p.action, p.effect)
                for p in authz.permissions[access.role_id]}
        # Taken from the company's own Full Access role, the settings grant left out, scoped to the copy.
        assert held == {("project_feature", COPY, "knowledge", "edit", 1), ("project_feature", COPY, "code", "view", 1)}
        assert access.grants == 2
        assert authz.user_roles[_user_id(state)] == [access.role_id]

    async def test_the_key_is_written_to_a_file_only_its_owner_reads(self, tmp_path: Path) -> None:
        stubs, state, _ = _stubs()
        key_file = tmp_path / "bench.key"
        access = await grant_access(stubs, COPY, key_file)
        assert key_file.read_text().strip() == "aic_test_1"
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        (minted,) = state.minted
        assert (minted.user_id, minted.company_id) == (_user_id(state), COMPANY)
        # The report a person reads names the file, never the key.
        assert "aic_test_1" not in json.dumps(asdict(access))
        assert access.key_file == str(key_file)

    async def test_a_key_file_left_readable_by_others_is_closed(self, tmp_path: Path) -> None:
        stubs, _, _ = _stubs()
        key_file = tmp_path / "bench.key"
        key_file.write_text("old\n")
        key_file.chmod(0o644)
        await grant_access(stubs, COPY, key_file)
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        assert key_file.read_text().strip() == "aic_test_1"


class TestASecondRun:
    async def test_it_adds_no_user_member_or_role_and_leaves_one_live_key(self, tmp_path: Path) -> None:
        stubs, state, authz = _stubs()
        first = await grant_access(stubs, COPY, tmp_path / "bench.key")
        second = await grant_access(stubs, COPY, tmp_path / "bench.key")
        assert len(state.created_users) == 1 and len(authz.members) == 1 and len(authz.created_roles) == 1
        assert second.role_id == first.role_id
        assert [k.is_active for k in state.keys.values()].count(True) == 1
        assert second.revoked_keys == 1
        assert (tmp_path / "bench.key").read_text().strip() == "aic_test_2"
        assert authz.user_roles[_user_id(state)] == [first.role_id]

    async def test_a_role_on_another_project_is_taken_away(self, tmp_path: Path) -> None:
        stubs, state, authz = _stubs()
        await grant_access(stubs, COPY, tmp_path / "bench.key")
        stray = Role(id=str(uuid.uuid4()), company_id=COMPANY, name="bench B", project_id=OTHER)
        authz.roles.append(stray)
        authz.user_roles[_user_id(state)].append(stray.id)
        access = await grant_access(stubs, COPY, tmp_path / "bench.key")
        assert authz.user_roles[_user_id(state)] == [access.role_id]
        assert access.unassigned == 1


class TestRefusals:
    async def test_a_project_this_tool_did_not_copy_is_refused_before_anything_is_written(self, tmp_path: Path) -> None:
        stubs, state, authz = _stubs(_project(marked=False))
        with pytest.raises(CopyRefusedError, match=COPY_MARK):
            await grant_access(stubs, COPY, tmp_path / "bench.key")
        assert not state.created_users and not authz.created_roles and not state.minted
        assert not (tmp_path / "bench.key").exists()

    async def test_a_company_without_a_full_access_role_is_refused(self, tmp_path: Path) -> None:
        stubs, state, _ = _stubs(authz=Authz(full_access=False))
        with pytest.raises(CopyRefusedError, match="Full Access"):
            await grant_access(stubs, COPY, tmp_path / "bench.key")
        assert not state.minted

    async def test_a_bench_user_who_is_a_platform_admin_is_refused(self, tmp_path: Path) -> None:
        stubs, state, _ = _stubs()
        state.users[BENCH_EMAIL] = UserInfo(id="u-admin", email=BENCH_EMAIL, role="admin", is_active=True)
        with pytest.raises(CopyRefusedError, match="admin"):
            await grant_access(stubs, COPY, tmp_path / "bench.key")
        assert not state.minted

    async def test_a_bench_user_who_manages_the_company_is_refused(self, tmp_path: Path) -> None:
        stubs, state, authz = _stubs()
        state.users[BENCH_EMAIL] = UserInfo(id="u-mgr", email=BENCH_EMAIL, role="user", is_active=True)
        authz.members.append(CompanyMember(id="m", company_id=COMPANY, user_id="u-mgr", is_company_manager=True,
                                           status="active"))
        with pytest.raises(CopyRefusedError, match="manag"):
            await grant_access(stubs, COPY, tmp_path / "bench.key")
        assert not state.minted


def test_the_command_line_takes_the_two_services_and_the_key_file() -> None:
    from ai_council_eval.dev_bench.__main__ import _parser

    args = _parser().parse_args(["access", "--project", COPY, "--state", "s:1", "--authz", "a:2",
                                 "--key-file", "/tmp/k"])
    assert (args.project, args.state, args.authz, args.key_file) == (COPY, "s:1", "a:2", "/tmp/k")
    assert bench_access.BENCH_EMAIL.endswith(".invalid")
