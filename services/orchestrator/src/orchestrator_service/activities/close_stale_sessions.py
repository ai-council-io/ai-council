"""Activity for the CloseStaleSessions sweeper.

Calls telemetry-service ``CloseStaleSessions`` RPC to flip ``ended_at``
on ``agent_session`` rows that have been inactive longer than the
cutoff. Defense-in-depth against orphans the SessionEnd hook missed
(mcp-server crash, hook delivery failure, headless client). Scheduled
every 15 min by ``CloseStaleSessionsWorkflow``.
"""
from __future__ import annotations

import logging

from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def close_stale_sessions_activity(inactivity_minutes: int = 60) -> int:
    """Invoke telemetry-service.CloseStaleSessions and return closed_count.

    The RPC handler clamps the value server-side, so passing 0 yields
    the server default (60). Failures bubble — the workflow's RetryPolicy
    handles transient errors, and the schedule will fire again in 15 min.
    """
    from ai_council_proto.ai_council.telemetry.v1 import (
        CloseStaleSessionsRequest,
        TelemetryServiceStub,
    )

    stub, channel = create_stub(TelemetryServiceStub, settings.telemetry_service_host)
    try:
        resp = await stub.close_stale_sessions(
            CloseStaleSessionsRequest(inactivity_minutes=inactivity_minutes),
        )
        if resp.closed_count:
            logger.info(
                "CloseStaleSessions swept %d orphaned agent_session row(s)",
                resp.closed_count,
            )
        return resp.closed_count
    except Exception:
        logger.exception("CloseStaleSessions RPC failed")
        raise
    finally:
        await close_channel_safely(channel)
