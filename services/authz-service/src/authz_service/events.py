"""Best-effort NATS publishing for cache invalidation (ADR-041, phase 2.3.b).

A permissions/membership mutation notifies the api-gateway to bust its
permission cache. This is an optimisation over the gateway's TTL — so every
failure is swallowed: a NATS hiccup must never fail an authz mutation, the cache
just falls back to expiring on its own.
"""

from __future__ import annotations

import logging

import nats
from ai_council_shared.authz_events import (
    PERMISSIONS_CHANGED_SUBJECT,
    encode_permissions_changed,
)

from authz_service.config import settings

logger = logging.getLogger(__name__)


async def publish_permissions_changed(company_id: str, user_id: str = "") -> None:
    """Notify that a company's permissions changed (empty ``user_id`` = company-wide)."""
    try:
        nc = await nats.connect(settings.nats_url)
        try:
            await nc.publish(
                PERMISSIONS_CHANGED_SUBJECT,
                encode_permissions_changed(company_id, user_id),
            )
            await nc.flush()
        finally:
            await nc.close()
    except Exception:
        logger.warning(
            "permissions_changed publish failed (best-effort) company=%s user=%s",
            company_id, user_id, exc_info=True,
        )
