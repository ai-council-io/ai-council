"""Pydantic schemas for the admin ``system_config`` REST surface
(T1.11.c.i, ADR-024 / P1.11)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class SystemConfigEntryResponse(BaseModel):
    """One row's metadata, plus the value for NON-SECRET keys only.

    The admin UI uses this for the per-key status badge ("configured at
    <date> by <user>") and, where ``value`` is present, to render an
    editable field holding what is actually stored.

    Secrets never appear here: state-service fills the value only for keys
    in ``NON_SECRET_SYSTEM_CONFIG_KEYS``, an opt-in list, so anything
    unclassified stays write-only by default. The gateway does not decide
    what is secret — it forwards whatever state-service chose to send, which
    keeps the classification in exactly one place.

    Write-only remains the rule for credentials (defence in depth against
    shoulder-surfing and inadvertent log capture); showing an instance URL
    or a public App ID buys nothing an attacker who already has admin
    couldn't get by overwriting it, and costs the admin the ability to
    verify what is configured.
    """

    key: str
    updated_at: str | None = None
    updated_by: str | None = None
    # Absent (None) for secrets and unclassified keys; present for the
    # addresses/identifiers the UI renders as ordinary editable fields.
    value: str | None = None


class ListSystemConfigResponse(BaseModel):
    entries: list[SystemConfigEntryResponse]


class SetSystemConfigRequest(BaseModel):
    """Payload for ``PUT /admin/system-config/{key}``.

    ``actor_id`` is **not** in the payload — api-gateway stamps it from
    ``request.state.user_id`` so the audit log records the admin's UUID
    even if a curl-driven request omits the field.
    """

    value: str = Field(..., min_length=1, max_length=16 * 1024)
