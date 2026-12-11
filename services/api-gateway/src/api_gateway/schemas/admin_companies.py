"""Schemas for the platform company-management REST surface (ADR-041 phase 6.1)."""
from __future__ import annotations

from pydantic import BaseModel


class CompanyAdminView(BaseModel):
    """A tenant company as seen by a platform admin."""

    id: str
    name: str
    slug: str = ""
    # "active" | "suspended" | "deleted".
    status: str = "active"
    created_by: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    # ADR-041 phase 8.2: filesystem root prefix members may browse for disk-create.
    disk_root: str = ""


class CompanyAdminListResponse(BaseModel):
    companies: list[CompanyAdminView]
    total: int = 0


class CreateCompanyBody(BaseModel):
    name: str
    # Optional human-readable identifier (unique); empty = stored as NULL.
    slug: str = ""
    # ADR-041 phase 8.2: optional filesystem root prefix for disk-create browsing.
    disk_root: str = ""


class UpdateCompanyBody(BaseModel):
    # Empty string leaves the field unchanged (partial patch).
    name: str = ""
    slug: str = ""
    # "active" | "suspended" — use DELETE for soft-delete.
    status: str = ""
    # ADR-041 phase 8.2: None leaves disk_root unchanged; "" clears it.
    disk_root: str | None = None
