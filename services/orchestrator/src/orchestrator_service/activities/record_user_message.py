"""Temporal activity writing the user's question row into workspace chat.

The ``user_message`` row used to be written by the two api-gateway submit
handlers (WS + REST) and by nothing else — so any submission path that
bypassed them (direct gRPC to the orchestrator, a future route, a scheduled
prompt) produced a transcript with the answer but not the question, observed
live 2026-08-06. Ownership moved here: ``submit_user_prompt`` is the single
choke point EVERY submit path funnels through, and it schedules this activity
for the row.

Writes through the same ``append_chat_message`` RPC the gateway used, with
the same fields, so the row is byte-identical to what the UI already renders
and state-service's idempotency dedup ((task_id, prompt_request_id, kind,
turn_seq)) keeps at most one of it even if some future caller writes twice.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    AppendChatMessageRequest,
    ChatMessage,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def record_user_message(
    task_id: str,
    user_id: str,
    prompt_request_id: str,
    content: str,
    attachments_json: str = "",
) -> bool:
    """Append the ``user_message`` row for a workspace turn.

    Returns ``True`` when state-service persisted (or deduped) a row.
    ``False`` means the task row is gone or its owner does not match —
    both benign for a history row; the turn itself has its own fate.

    Raises:
        ValueError: ``task_id`` or ``prompt_request_id`` empty.
        grpclib.GRPCError: state-service transport failure. Propagates so
            the caller's Temporal retry policy can try again — the write is
            idempotent per (task, prompt_request), so a retry cannot
            duplicate the row.
    """
    if not task_id:
        raise ValueError("task_id is required")
    if not prompt_request_id:
        raise ValueError("prompt_request_id is required")

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.append_chat_message(
            AppendChatMessageRequest(
                message=ChatMessage(
                    task_id=task_id,
                    user_id=user_id,
                    prompt_request_id=prompt_request_id,
                    role="user",
                    kind="user_message",
                    content=content,
                    attachments_json=attachments_json,
                    # user_message is always the first row of its turn.
                    turn_seq=0,
                ),
            ),
        )
    finally:
        await close_channel_safely(channel)

    persisted = resp.message.id != 0
    logger.info(
        "Question row persisted by orchestrator: task=%s prompt=%s rows=%d",
        task_id, prompt_request_id, persisted,
    )
    return persisted
