"""Temporal activity for persisting the worker's claude session id.

The workflow drives the worker turn but must not do I/O itself (determinism),
so this thin activity wraps the one state-service write the choreography needs:
``set_task_session_id`` — persist the worker session id so it survives a steer
turn, an internal dispatch, or an api-gateway restart mid-turn.

(The legacy turn-based mentor's activities — ``append_chat_row`` and
``set_task_mentor_session_id`` — were removed with the live-mentor redesign;
mentor interventions now stream as ``mentor_message`` PromptEvents persisted by
the agent-gateway, not by workflow-driven chat rows.)

Best-effort: a state-service blip must not abort a chat turn, so failures are
logged and swallowed rather than raised.
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    SetTaskSessionIdRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def set_task_session_id(task_id: str, session_id: str) -> None:
    """Persist the WORKER session id on the task row. Best-effort.

    The api-gateway WS handler also persists this from the streamed
    PromptEvents (``task_ws.py``), but only when a client is subscribed to
    the first turn's ``request_id``. The workflow persists it authoritatively
    so the worker session survives a steer-only turn, an internal dispatch,
    or an api-gateway restart mid-turn.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.set_task_session_id(
            SetTaskSessionIdRequest(task_id=task_id, session_id=session_id),
        )
    except Exception:
        logger.warning(
            "worker session-id persist failed (task=%s)", task_id, exc_info=True,
        )
    finally:
        await close_channel_safely(channel)


__all__ = ["set_task_session_id"]
