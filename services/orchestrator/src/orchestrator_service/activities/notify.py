from __future__ import annotations

import json
import logging
from typing import Any

import nats
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def publish_event(
    project_id: str,
    event_type: str,
    errors: list[str] | None = None,
) -> dict[str, Any]:
    """Activity: publish an analysis event to NATS.

    Sends an event to the topic ai-council.analysis.{event_type}
    so that interested services can subscribe to it.

    Args:
        project_id: project identifier
        event_type: event type (completed, failed, cancelled, etc.)
        errors: list of errors (if any)

    Returns:
        Dict with publish result
    """
    subject = f"ai-council.analysis.{event_type}"
    payload = {
        "project_id": project_id,
        "event_type": event_type,
        "errors": errors or [],
    }

    logger.info(
        "Publishing event: subject=%s, project=%s",
        subject,
        project_id,
    )

    try:
        nc = await nats.connect(settings.nats_url)
        try:
            await nc.publish(
                subject,
                json.dumps(payload).encode("utf-8"),
            )
            await nc.drain()
        finally:
            if nc.is_connected:
                await nc.close()

        logger.info("Event published: %s", subject)
        return {
            "success": True,
            "subject": subject,
            "payload": payload,
        }

    except Exception as exc:
        # NATS unavailability is not critical — log and continue
        logger.warning(
            "Could not publish event %s: %s (NATS may be unavailable)",
            subject,
            exc,
        )
        return {
            "success": True,
            "subject": subject,
            "payload": payload,
            "warning": f"NATS unavailable: {exc}",
        }
