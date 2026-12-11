"""Temporal activity: re-evaluate convention bindings after analysis."""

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

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: Wall-clock granted to each of the two rebind steps (2.5 conventions, 2.6 knowledge), in
#: seconds. Declared beside the activities that spend it: the workflow builds its
#: ``start_to_close`` from it (``analyze_project.REBIND_ACTIVITY_BUDGET``) and each rebind's
#: graph stub derives its deadline from it, so the transport is never the cap that fires
#: while graph-service is still inside its own, shorter ``REBIND_BUDGET_S``.
REBIND_ACTIVITY_BUDGET_S = 2 * 60


@activity.defn
async def rebind_conventions(project_id: str) -> dict[str, Any]:
    """Re-evaluate all convention bindings for a project.

    Called after analysis completion so that newly created entities
    are picked up by convention binding conditions.

    The hint is ``Any`` because the returned object IS graph-service's payload,
    not a dict this function builds. Temporal validates an activity result
    against this annotation while decoding it inside the workflow, so a hint
    narrower than whatever the producer decides to send fails where no caller
    can catch it — the workflow task fails to activate and Temporal retries it
    forever. ``version_project_edges`` is the incident (2026-08-18): a run whose
    graph was already written sat at 61% for days. The counts are ints today;
    that is the producer's business, not this annotation's.
    """
    import json

    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(REBIND_ACTIVITY_BUDGET_S),
    )
    try:
        resp = await stub.rebind_conventions(
            ProjectRequest(project_id=project_id),
        )
        result = json.loads(resp.json_payload)
        logger.info(
            "Rebound conventions for %s: %d conventions, %d bindings",
            project_id,
            result.get("conventions_processed", 0),
            result.get("total_bindings", 0),
        )
        return result
    except Exception:
        logger.warning(
            "Convention rebinding failed for %s (non-critical)",
            project_id,
            exc_info=True,
        )
        return {"conventions_processed": 0, "total_bindings": 0}
    finally:
        await close_channel_safely(channel)
