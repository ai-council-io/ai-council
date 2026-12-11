from __future__ import annotations

from typing import Annotated

import email_validator
from email_validator import validate_email
from pydantic import BaseModel, BeforeValidator

# Allow .local domains — this is a local analysis tool, not a public email service.
if "local" in email_validator.SPECIAL_USE_DOMAIN_NAMES:
    email_validator.SPECIAL_USE_DOMAIN_NAMES.remove("local")


def _validate_email(v: str) -> str:
    """Validate email via email-validator, allowing .local TLD."""
    result = validate_email(v, check_deliverability=False)
    return result.normalized


Email = Annotated[str, BeforeValidator(_validate_email)]


class LoginRequest(BaseModel):
    """Login with email and password."""

    email: Email
    password: str


class UserInfo(BaseModel):
    """Public user info."""

    id: str
    email: str
    name: str
    role: str = "user"
    draft_mode: bool = False


class WhoAmIResponse(BaseModel):
    """Caller identity resolved straight from the validated request state.

    Single source of truth for "who is this bearer" — works for both ``aic_``
    keys and ``vm_agent`` JWTs (AuthMiddleware stamps ``request.state`` for
    both). Consumed by the MCP server to attribute telemetry per-user. No DB
    lookup — every field is already on ``request.state``.
    """

    user_id: str = ""
    user_email: str = ""
    company_id: str = ""
    jwt_type: str = ""


class AuthResponse(BaseModel):
    """Auth response with JWT token."""

    access_token: str
    token_type: str = "bearer"
    user: UserInfo


class SetupStatusResponse(BaseModel):
    """Whether initial setup is needed."""

    needs_setup: bool


class EffectivePermissionItem(BaseModel):
    """One resolved permission grant (for UI gating). ADR-041 phase 5.1."""

    resource_type: str
    scope_id: str
    feature: str
    action: str
    allow: bool


class MePermissionsResponse(BaseModel):
    """The caller's effective permissions in their active company (ADR-041 phase 5.1).

    The UI gates features from this: ``is_platform_admin`` → everything allowed;
    ``is_company_manager`` → everything within the company; otherwise check
    ``permissions`` (deny-override lattice mirrored client-side). ``permissions``
    is empty for admins (the flag is enough) and on a fail-closed authz outage.

    ``access_enabled`` is False when the server refuses every check this caller could make —
    a removed membership, a suspended company, or an authz outage (fail-closed) — the owner
    bypass included (ADR-120). The UI applies that bypass itself, so it needs the flag to refuse
    it too. No default: each producer states it.
    """

    user_id: str
    company_id: str
    is_platform_admin: bool
    is_company_manager: bool
    access_enabled: bool
    permissions: list[EffectivePermissionItem]
