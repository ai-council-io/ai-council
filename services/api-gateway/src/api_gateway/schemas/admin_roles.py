"""Schemas for the admin role / permission-matrix REST surface (ADR-041 phase 6.1)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class RoleView(BaseModel):
    id: str
    company_id: str
    name: str
    description: str = ""
    is_system: bool = False
    # Project this role is tied to; "" = global (company-wide) role (ADR-041 phase 6.2).
    project_id: str = ""


class RoleListResponse(BaseModel):
    roles: list[RoleView]


class CreateRoleBody(BaseModel):
    company_id: str
    name: str
    description: str = ""
    # Tie the role to a project (its grants auto-scope to it); "" = global role.
    project_id: str = ""


class UpdateRoleBody(BaseModel):
    # Empty string = leave unchanged.
    name: str = ""
    description: str = ""


class PermissionView(BaseModel):
    resource_type: str
    scope_id: str
    feature: str
    action: str
    # 1 = allow, 0 = deny.
    effect: int


class PermissionListResponse(BaseModel):
    permissions: list[PermissionView]


class SetPermissionBody(BaseModel):
    resource_type: str
    scope_id: str = ""
    feature: str = ""
    action: str
    effect: int = Field(..., ge=0, le=1)


class DeletePermissionBody(BaseModel):
    resource_type: str
    scope_id: str = ""
    feature: str = ""
    action: str


class RoleMembersResponse(BaseModel):
    user_ids: list[str]


class AssignMemberBody(BaseModel):
    user_id: str
