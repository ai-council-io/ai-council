"""The bench user of measurement B: one account of the stand that sees the bench copy and nothing else.

Variant B's agent reaches Council through hooks and MCP under an `aic_` key, and the gateway shows a key's
owner only the projects a role ties it to (ADR-045). So the user B works as holds exactly one role — tied
to the copy, carrying the project grants of the company's own Full Access role — and nothing that would see
past it: not a platform admin, not a company manager, no role on another project. A live keycloak project
holds the answers of the measured tasks; a key that could open it would make the measurement worthless.

What it does, every run, and idempotently: finds or creates the user, makes it an ordinary member of the
copy's company, finds or creates the copy's role and sets its grants, leaves that role as the user's only
one, revokes the user's keys and mints one, written to a file only its owner reads. The key is never
printed. What it does not do: check what the key can see through the gateway — that is the reading side,
`check.sh --council` in the bench VM repository, run against the live stand.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    AssignRoleRequest,
    CreateRoleRequest,
    ListCompanyMembersRequest,
    ListPermissionsRequest,
    ListRolesRequest,
    ListUserRolesRequest,
    Permission,
    Role,
    SetPermissionRequest,
    UnassignRoleRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateApiKeyRequest,
    CreateUserRequest,
    GetUserByEmailRequest,
    ListApiKeysRequest,
    Project,
    RevokeApiKeyRequest,
    UserInfo,
)

from ai_council_eval.dev_bench.project_copy import CopyRefusedError, read_project, refuse_unmarked, retried_call

#: `.invalid` is reserved (RFC 2606): no mail to this address can ever reach anyone.
BENCH_EMAIL = "kc-bench-b@bench.invalid"
BENCH_NAME = "keycloak bench B"
ROLE_NAME = "bench B"
KEY_NAME = "kc-bench-b"
#: The company role authz-service seeds with every grant of its catalog (`AuthzRepository.ensure_builtin_roles`).
FULL_ACCESS = "Full Access"
PROJECT_FEATURE = "project_feature"
_ALLOW = 1


@dataclass(frozen=True)
class AccessStubs:
    state: Any
    authz: Any


@dataclass(frozen=True)
class Access:
    """What a person reads after a run: who, which role, how much it grants — and where the key is, not it."""

    user_id: str
    company_id: str
    project_id: str
    role_id: str
    grants: int
    unassigned: int
    revoked_keys: int
    key_file: str


async def grant_access(stubs: AccessStubs, project_id: str, key_file: Path) -> Access:
    project = await read_project(stubs.state, project_id)
    refuse_unmarked(project, "opened to the bench user")
    grants = await full_access_grants(stubs.authz, project.company_id)
    user = await bench_user(stubs.state)
    await ensure_member(stubs.authz, project.company_id, user.id)
    role = await copy_role(stubs.authz, project)
    for grant in grants:
        await retried_call(stubs.authz.set_permission, SetPermissionRequest(
            role_id=role.id, resource_type=PROJECT_FEATURE, scope_id=project.id, feature=grant.feature,
            action=grant.action, effect=_ALLOW))
    unassigned = await leave_only(stubs.authz, user.id, project.company_id, role.id)
    revoked = await revoke_keys(stubs.state, user.id)
    minted = await stubs.state.create_api_key(CreateApiKeyRequest(
        user_id=user.id, name=KEY_NAME, company_id=project.company_id))
    write_key(key_file, minted.raw_key)
    return Access(user.id, project.company_id, project.id, role.id, len(grants), unassigned, revoked, str(key_file))


async def full_access_grants(authz: Any, company_id: str) -> list[Permission]:  # noqa: ANN401 — a stub
    """The project grants of the company's Full Access role, read off the role: the catalog behind it moves,
    and a list kept here would fall behind it."""
    roles = (await retried_call(authz.list_roles, ListRolesRequest(company_id=company_id))).roles
    full = next((r for r in roles if r.name == FULL_ACCESS and not r.project_id), None)
    if full is None:
        msg = f"company {company_id} has no {FULL_ACCESS} role to take the bench role's grants from"
        raise CopyRefusedError(msg)
    held = (await retried_call(authz.list_permissions, ListPermissionsRequest(role_id=full.id))).permissions
    return [p for p in held if p.resource_type == PROJECT_FEATURE and p.effect == _ALLOW]


async def bench_user(state: Any) -> UserInfo:  # noqa: ANN401 — a betterproto stub
    """The bench user, created with a password nobody holds: its key is the only way in."""
    found = await retried_call(state.get_user_by_email, GetUserByEmailRequest(email=BENCH_EMAIL))
    if not found.found:
        created = await state.create_user(CreateUserRequest(
            email=BENCH_EMAIL, name=BENCH_NAME, password=secrets.token_urlsafe(48), role="user"))
        return created.user
    if found.user.role == "admin":
        msg = f"{BENCH_EMAIL} is a platform admin and sees every project; the bench user must not be one"
        raise CopyRefusedError(msg)
    return found.user


async def ensure_member(authz: Any, company_id: str, user_id: str) -> None:  # noqa: ANN401 — a stub
    members = (await retried_call(authz.list_company_members,
                                  ListCompanyMembersRequest(company_id=company_id))).members
    member = next((m for m in members if m.user_id == user_id), None)
    if member is None:
        await authz.add_company_member(AddCompanyMemberRequest(company_id=company_id, user_id=user_id))
        return
    if member.is_company_manager or member.status != "active":
        msg = (f"{BENCH_EMAIL} is in company {company_id} as {member.status}"
               f"{', managing it' if member.is_company_manager else ''}; a manager sees every project of the "
               "company and a suspended member none — make it an active ordinary member first")
        raise CopyRefusedError(msg)


async def copy_role(authz: Any, project: Project) -> Role:  # noqa: ANN401 — a stub
    """The role tied to the copy; authz-service scopes its project grants to it (ADR-045)."""
    roles = (await retried_call(authz.list_roles, ListRolesRequest(company_id=project.company_id))).roles
    held = next((r for r in roles if r.project_id == project.id and r.name == ROLE_NAME), None)
    if held is not None:
        return held
    return (await authz.create_role(CreateRoleRequest(
        company_id=project.company_id, name=ROLE_NAME, project_id=project.id,
        description=f"measurement B on {project.name}: the bench user's only role"))).role


async def leave_only(authz: Any, user_id: str, company_id: str, role_id: str) -> int:  # noqa: ANN401
    """Make `role_id` the user's one role in the company; returns how many others were taken away."""
    held = (await retried_call(authz.list_user_roles,
                               ListUserRolesRequest(user_id=user_id, company_id=company_id))).role_ids
    for other in (r for r in held if r != role_id):
        await retried_call(authz.unassign_role, UnassignRoleRequest(role_id=other, user_id=user_id))
    if role_id not in held:
        await authz.assign_role(AssignRoleRequest(role_id=role_id, user_id=user_id))
    return sum(1 for r in held if r != role_id)


async def revoke_keys(state: Any, user_id: str) -> int:  # noqa: ANN401 — a betterproto stub
    keys = (await retried_call(state.list_api_keys, ListApiKeysRequest(user_id=user_id))).keys
    live = [k for k in keys if k.is_active]
    for key in live:
        await retried_call(state.revoke_api_key, RevokeApiKeyRequest(key_id=key.id, user_id=user_id))
    return len(live)


def write_key(path: Path, raw_key: str) -> None:
    """The key into a file only its owner reads — created so, and closed if it was left open before."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(raw_key + "\n")
    path.chmod(0o600)
