"""Request/response schemas for company-context endpoints (ADR-041, phase 1.5.b)."""

from __future__ import annotations

from pydantic import BaseModel


class CompanyView(BaseModel):
    """A company the caller belongs to, with their role in it."""

    id: str
    name: str
    slug: str = ""
    is_company_manager: bool = False
    member_status: str = "active"


class CompaniesResponse(BaseModel):
    companies: list[CompanyView]
    active_company_id: str = ""


class SwitchCompanyRequest(BaseModel):
    company_id: str


class SwitchCompanyResponse(BaseModel):
    access_token: str
    company_id: str


class RoleRef(BaseModel):
    """A company role reference (id + display name) for the Access screen chips."""

    id: str
    name: str


class AddMemberRequest(BaseModel):
    email: str
    # Optional — used only when creating a brand-new user (no email/invite infra,
    # so an initial password must be supplied by the admin/manager).
    name: str = ""
    password: str = ""
    is_company_manager: bool = False
    # Optional company roles to assign immediately after the membership is created
    # (single "Add user" flow: resolve-or-create user → membership → roles).
    role_ids: list[str] = []


class UpdateMemberRequest(BaseModel):
    """Partial update of a membership (Manager toggle / status) — inline edit."""

    # None leaves the manager flag unchanged; True/False sets it.
    is_company_manager: bool | None = None
    # "" leaves status unchanged; "active" | "suspended" sets it.
    status: str = ""


class SetMemberPasswordRequest(BaseModel):
    """Admin/manager reset of a member's password (no old-password check)."""

    new_password: str


class MemberResponse(BaseModel):
    user_id: str
    company_id: str
    is_company_manager: bool
    status: str


class CompanyMemberDetail(BaseModel):
    """A company member with their user details + company roles resolved."""

    user_id: str
    email: str = ""
    name: str = ""
    is_company_manager: bool = False
    status: str = "active"
    # The company roles currently assigned to this member (chips on the row).
    roles: list[RoleRef] = []


class CompanyMembersResponse(BaseModel):
    members: list[CompanyMemberDetail]


class UserSearchResult(BaseModel):
    """A global user candidate for the "add existing user" picker."""

    id: str
    email: str
    name: str


class UserSearchResponse(BaseModel):
    users: list[UserSearchResult]


class CompanyProjectView(BaseModel):
    """A company project for the Access-screen projects table (ADR-041 phase 6.2)."""

    id: str
    name: str
    owner_id: str = ""


class CompanyProjectsResponse(BaseModel):
    projects: list[CompanyProjectView]
