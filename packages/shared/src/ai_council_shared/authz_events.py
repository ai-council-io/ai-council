"""Shared NATS contract for authz cache invalidation (ADR-041, phase 2.3.b).

authz-service publishes on :data:`PERMISSIONS_CHANGED_SUBJECT` whenever a
company's permissions/roles/memberships change; the api-gateway subscribes and
busts its permission cache. Keeping the subject + payload codec here means the
two services can never drift on the wire format.
"""

from __future__ import annotations

import json

PERMISSIONS_CHANGED_SUBJECT = "ai-council.authz.permissions_changed"


def encode_permissions_changed(company_id: str, user_id: str = "") -> bytes:
    """Encode a permissions-changed event. Empty ``user_id`` = company-wide."""
    return json.dumps({"company_id": company_id, "user_id": user_id}).encode("utf-8")


def decode_permissions_changed(raw: bytes) -> tuple[str, str] | None:
    """Decode to ``(company_id, user_id)``; None on malformed / missing company."""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    company_id = str(body.get("company_id") or "")
    if not company_id:
        return None
    return company_id, str(body.get("user_id") or "")
