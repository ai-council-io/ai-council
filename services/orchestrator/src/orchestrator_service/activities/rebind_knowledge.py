"""Temporal activity: re-link knowledge entries after analysis."""

from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    ProjectRequest,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity

# One allowance for both rebind steps, declared once beside the first.
from orchestrator_service.activities.rebind_conventions import REBIND_ACTIVITY_BUDGET_S
from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def rebind_knowledge(project_id: str) -> dict[str, Any]:
    """Re-link all knowledge entries for a project.

    Called after analysis completion so that newly created entities
    (e.g. File nodes from filesystem scan) are picked up by
    knowledge affected_patterns.

    The hint is ``Any`` for the reason spelled out in
    ``rebind_conventions``: the returned object IS graph-service's payload, and
    an annotation narrower than what the producer sends breaks decoding inside
    the workflow, where nothing can catch it.
    """
    import json

    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(REBIND_ACTIVITY_BUDGET_S),
    )
    try:
        resp = await stub.rebind_knowledge(
            ProjectRequest(project_id=project_id),
        )
        result = json.loads(resp.json_payload)
        # Coverage, not just work done: "63 entries" reads like a finished pass at any size.
        # The domain pass is bounded by its own budget and stops cleanly when it runs out, so
        # a partial result is a NORMAL outcome that must still be legible — that is the whole
        # difference between this and the killed activity that said nothing for 1 440 analyses.
        processed = int(result.get("entries_processed", 0))
        available = int(result.get("entries_available", processed))
        logger.info(
            "Rebound knowledge for %s: %d of %d entries, %d links",
            project_id, processed, available, int(result.get("total_links", 0)),
        )
        if processed < available:
            logger.warning(
                "Knowledge rebind covered %d of %d entries for %s — the rest keep their "
                "existing bindings until a later pass reaches them. A pass that suddenly "
                "covers far less than before usually means the fqn TEXT index is missing.",
                processed, available, project_id,
            )
        return result
    except Exception:
        logger.warning(
            "Knowledge rebinding failed for %s (non-critical)",
            project_id,
            exc_info=True,
        )
        return {"entries_processed": 0, "total_links": 0}
    finally:
        await close_channel_safely(channel)
