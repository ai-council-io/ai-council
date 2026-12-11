"""NATS subscriber that busts the gateway permission cache (ADR-041, phase 2.3.b).

authz-service publishes a permissions-changed event on every membership/role/
permission mutation; this subscriber invalidates the affected cache entry so the
change is visible immediately instead of waiting out the TTL. Best-effort: if
NATS is unreachable the gateway still starts and the cache relies on TTL.
"""

from __future__ import annotations

import logging

import nats
from ai_council_shared.authz_events import (
    PERMISSIONS_CHANGED_SUBJECT,
    decode_permissions_changed,
)
from nats.aio.client import Client
from nats.aio.msg import Msg

from api_gateway.authz_cache import PermissionCache, permission_cache

logger = logging.getLogger(__name__)


def handle_permissions_changed(raw: bytes, cache: PermissionCache) -> None:
    """Invalidate the affected user entry, or the whole company when user-less."""
    decoded = decode_permissions_changed(raw)
    if decoded is None:
        logger.warning("permissions_changed: malformed payload, ignoring")
        return
    company_id, user_id = decoded
    if user_id:
        cache.invalidate(user_id, company_id)
    else:
        cache.invalidate_company(company_id)


async def start_authz_subscriber(nats_url: str) -> Client | None:
    """Connect + subscribe; returns the connection (None when NATS is down)."""
    try:
        nc = await nats.connect(nats_url)
    except Exception:
        logger.warning(
            "authz cache subscriber: NATS connect failed; cache relies on TTL only",
            exc_info=True,
        )
        return None

    async def _cb(msg: Msg) -> None:
        handle_permissions_changed(msg.data, permission_cache)

    await nc.subscribe(PERMISSIONS_CHANGED_SUBJECT, cb=_cb)
    logger.info("authz cache subscriber listening on %s", PERMISSIONS_CHANGED_SUBJECT)
    return nc
