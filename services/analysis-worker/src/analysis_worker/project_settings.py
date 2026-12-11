"""Per-project analysis settings read from state-service (ADR-035).

The analysis path needs a couple of the project's ``settings`` sections at run
time. Reading them here — inside the activity, once per run — rather than
threading them through the Temporal workflow keeps the workflow signature free
of settings churn and guarantees the run sees the value the operator saved most
recently.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import GetProjectRequest, StateServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.smell_exclusions import parse_smell_exclusions

from analysis_worker.config import settings

logger = logging.getLogger(__name__)


async def fetch_smell_exclusions(project_id: str) -> tuple[str, ...]:
    """The project's smell-exclusion patterns; ``()`` when unset or unreadable.

    Degrading to "nothing excluded" is deliberate: an unreachable state-service
    must cost the operator some suppressed noise, never the whole analysis.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.get_project(GetProjectRequest(id=project_id))
    except Exception:
        logger.warning(
            "Could not read smell exclusions for project %s — "
            "continuing with none", project_id, exc_info=True,
        )
        return ()
    finally:
        await close_channel_safely(channel)
    if not resp.project:
        return ()
    return parse_smell_exclusions(resp.project.settings_json)
