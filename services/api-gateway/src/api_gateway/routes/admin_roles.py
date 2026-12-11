"""Admin role + permission-matrix REST surface (ADR-041 phase 6.1.b).

Thin proxy to authz-service's role/permission/assignment RPCs. Every route is
gated on **platform admin, Company Manager of the target company, or a member
holding ``settings:user_management`` there** (``view`` reads, ``edit`` changes —
ADR-120, ``enforce_user_management``); role-scoped routes additionally verify the
role belongs to that company (so an administrator of one company cannot edit
another company's role by id). The tri-state permission
matrix maps to: ``PUT`` a cell = allow/deny (effect 1/0), ``DELETE`` a cell =
undefined.
"""
from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.authz.v1 import (
    AssignRoleRequest,
    CreateRoleRequest,
    DeletePermissionRequest,
    ListPermissionsRequest,
    ListRoleMembersRequest,
    ListRolesRequest,
    SetPermissionRequest,
    SoftDeleteRoleRequest,
    UnassignRoleRequest,
    UpdateRoleRequest,
)
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_user_management
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import LICENCE_AND_POLICY_STATUSES, grpc_error_to_http_text
from api_gateway.schemas.admin_roles import (
    AssignMemberBody,
    CreateRoleBody,
    DeletePermissionBody,
    PermissionListResponse,
    PermissionView,
    RoleListResponse,
    RoleMembersResponse,
    RoleView,
    SetPermissionBody,
    UpdateRoleBody,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin/roles", tags=["admin-roles"])


def _http(exc: GRPCError) -> HTTPException:
    """An authz refusal through the gateway's one table (ADR-122).

    ``FAILED_PRECONDITION`` → 403 and ``RESOURCE_EXHAUSTED`` → 402 are this family's —
    :data:`api_gateway.grpc_errors.LICENCE_AND_POLICY_STATUSES` says why. Every other status
    is the table's; the private table this replaced sent PERMISSION_DENIED to 500.
    """
    return grpc_error_to_http_text(
        exc, fallback="authz error", overrides=LICENCE_AND_POLICY_STATUSES,
    )


async def _call(coro: Any) -> Any:  # noqa: ANN401 — passthrough to a betterproto call
    """Await an authz RPC, mapping transport/breaker faults to 503."""
    try:
        return await coro
    except GRPCError as exc:
        raise _http(exc) from exc
    except RuntimeError as exc:  # breaker open / channel acquisition
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
        ) from exc


def _role_view(r: Any) -> RoleView:  # noqa: ANN401 — betterproto Role
    return RoleView(
        id=r.id, company_id=r.company_id, name=r.name,
        description=r.description, is_system=r.is_system,
        project_id=getattr(r, "project_id", "") or "",
    )


def _perm_view(p: Any) -> PermissionView:  # noqa: ANN401 — betterproto Permission
    return PermissionView(
        resource_type=p.resource_type, scope_id=p.scope_id,
        feature=p.feature, action=p.action, effect=p.effect,
    )


async def _verify_role_in_company(
    grpc_pool: GRPCClientPool, role_id: str, company_id: str,
) -> None:
    """404 unless ``role_id`` belongs to ``company_id`` (existence-scoped to the
    caller's managed company)."""
    resp = await _call(
        grpc_pool.authz.list_roles(
            ListRolesRequest(company_id=company_id, include_deleted=True),
        ),
    )
    if role_id not in {r.id for r in resp.roles}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")


# --- Role CRUD ---


@router.get("", response_model=RoleListResponse)
async def list_roles(
    request: Request, company_id: str = Query(...),
) -> RoleListResponse:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=False)
    resp = await _call(grpc_pool.authz.list_roles(ListRolesRequest(company_id=company_id)))
    return RoleListResponse(roles=[_role_view(r) for r in resp.roles])


@router.post("", response_model=RoleView, status_code=status.HTTP_201_CREATED)
async def create_role(request: Request, body: CreateRoleBody) -> RoleView:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, body.company_id, write=True)
    resp = await _call(
        grpc_pool.authz.create_role(
            CreateRoleRequest(
                company_id=body.company_id, name=body.name, description=body.description,
                project_id=body.project_id or "",
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )
    return _role_view(resp.role)


@router.patch("/{role_id}", response_model=RoleView)
async def update_role(
    request: Request, role_id: str, body: UpdateRoleBody,
    company_id: str = Query(...),
) -> RoleView:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    resp = await _call(
        grpc_pool.authz.update_role(
            UpdateRoleRequest(
                role_id=role_id, name=body.name, description=body.description,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )
    return _role_view(resp.role)


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(
    request: Request, role_id: str, company_id: str = Query(...),
) -> None:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    await _call(
        grpc_pool.authz.soft_delete_role(
            SoftDeleteRoleRequest(
                role_id=role_id,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )


# --- Permission matrix ---


@router.get("/{role_id}/permissions", response_model=PermissionListResponse)
async def list_permissions(
    request: Request, role_id: str, company_id: str = Query(...),
) -> PermissionListResponse:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=False)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    resp = await _call(
        grpc_pool.authz.list_permissions(ListPermissionsRequest(role_id=role_id)),
    )
    return PermissionListResponse(permissions=[_perm_view(p) for p in resp.permissions])


@router.put("/{role_id}/permissions", response_model=PermissionView)
async def set_permission(
    request: Request, role_id: str, body: SetPermissionBody,
    company_id: str = Query(...),
) -> PermissionView:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    resp = await _call(
        grpc_pool.authz.set_permission(
            SetPermissionRequest(
                role_id=role_id, resource_type=body.resource_type,
                scope_id=body.scope_id, feature=body.feature,
                action=body.action, effect=body.effect,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )
    return _perm_view(resp.permission)


@router.delete("/{role_id}/permissions", status_code=status.HTTP_204_NO_CONTENT)
async def delete_permission(
    request: Request, role_id: str, body: DeletePermissionBody,
    company_id: str = Query(...),
) -> None:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    await _call(
        grpc_pool.authz.delete_permission(
            DeletePermissionRequest(
                role_id=role_id, resource_type=body.resource_type,
                scope_id=body.scope_id, feature=body.feature, action=body.action,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )


# --- Role assignments ---


@router.get("/{role_id}/members", response_model=RoleMembersResponse)
async def list_members(
    request: Request, role_id: str, company_id: str = Query(...),
) -> RoleMembersResponse:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=False)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    resp = await _call(
        grpc_pool.authz.list_role_members(ListRoleMembersRequest(role_id=role_id)),
    )
    return RoleMembersResponse(user_ids=list(resp.user_ids))


@router.post("/{role_id}/members", status_code=status.HTTP_201_CREATED)
async def assign_member(
    request: Request, role_id: str, body: AssignMemberBody,
    company_id: str = Query(...),
) -> dict[str, str]:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    await _call(
        grpc_pool.authz.assign_role(
            AssignRoleRequest(
                role_id=role_id, user_id=body.user_id,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )
    return {"role_id": role_id, "user_id": body.user_id}


@router.delete("/{role_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unassign_member(
    request: Request, role_id: str, user_id: str, company_id: str = Query(...),
) -> None:
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    await _verify_role_in_company(grpc_pool, role_id, company_id)
    await _call(
        grpc_pool.authz.unassign_role(
            UnassignRoleRequest(
                role_id=role_id, user_id=user_id,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        ),
    )
