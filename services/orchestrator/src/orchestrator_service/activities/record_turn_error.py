"""Temporal activity writing a terminal error row for a failed turn dispatch.

Every workspace turn must end with a terminal row in chat history — that row
is the single completion oracle both the live UI and a reloading client read
(ADR-043 invariant I3). agent-gateway guarantees it for turns it managed to
start: once a turn is armed, its supervisor terminalizes it on agent reply,
agent disconnect, or max-silence expiry.

This activity covers the gap on the other side of that boundary — a dispatch
that failed before any gateway terminal exists. Two honest verdicts, picked by
the workflow's ``turn_failure_terminal``:

* ``dispatch_failed`` — the turn provably NEVER STARTED (an unbroken chain of
  synchronous refusals from a live gateway). "Nothing ran; safe to re-send."
* ``dispatch_lost`` — contact was lost during dispatch and the turn MAY have
  run. The message must say so and point the reader at the stand's diff
  before re-sending.

Without this the user's message sits in the chat with no reply and no
explanation, forever.

Writes through the same ``RecordPromptEvents`` stream agent-gateway uses, so
the row is byte-identical to a gateway-produced terminal and needs no special
handling downstream. state-service enforces at-most-one terminal per turn, so
this is safe to call even if the gateway independently decided to terminalize
the same turn.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

from ai_council_proto.ai_council.agent.v1 import TokenUsage
from ai_council_proto.ai_council.state.v1 import (
    PromptChatEventEnvelope,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.prompt_events import tokens_payload
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: The verdicts the workflow gives only to a turn that provably never reached a runner
#: (``turn_failure_terminal``'s ``dispatch_failed``, a deferred turn given up as ``not_run``). Such a turn
#: spent nothing, and its row says so; any other failure may have run, and what it spent is unknown.
_NEVER_RAN_CODES = frozenset({"dispatch_failed", "not_run"})


def _payload(code: str, message: str) -> dict[str, object]:
    """The terminal row's payload; a turn that never ran says it spent nothing."""
    payload: dict[str, object] = {"message": message, "code": code}
    if code in _NEVER_RAN_CODES:
        payload["tokens"] = tokens_payload(TokenUsage(reported=True))
    return payload


@activity.defn
async def record_turn_error(
    task_id: str,
    prompt_request_id: str,
    code: str,
    message: str,
) -> bool:
    """Append one terminal ``error`` row to a turn's chat history.

    Returns ``True`` when state-service persisted a row. ``False`` means the
    turn already had a terminal (state-service deduped) or the task row is
    gone — both benign, and neither worth failing a workflow over.

    Raises:
        ValueError: ``task_id`` or ``prompt_request_id`` empty.
        grpclib.GRPCError: state-service transport failure. Propagates so the
            caller's Temporal retry policy can try again — the write is
            idempotent per turn, so a retry cannot duplicate the row.
    """
    if not task_id:
        raise ValueError("task_id is required")
    if not prompt_request_id:
        raise ValueError("prompt_request_id is required")

    envelope = PromptChatEventEnvelope(
        task_id=task_id,
        user_id="",  # derived from task_id by state-service
        prompt_request_id=prompt_request_id,
        event_kind="error",
        payload_json=json.dumps(_payload(code, message)),
    )

    async def _one_envelope() -> AsyncIterator[PromptChatEventEnvelope]:
        yield envelope

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.record_prompt_events(_one_envelope())
    finally:
        await close_channel_safely(channel)

    logger.info(
        "Turn terminalized by orchestrator: task=%s prompt=%s code=%s rows=%d",
        task_id, prompt_request_id, code, resp.rows_persisted,
    )
    return resp.rows_persisted > 0
