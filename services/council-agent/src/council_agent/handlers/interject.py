"""``Interject`` op handler — the human speaking into a running turn.

Why this is not "send a message"
--------------------------------

A workspace turn used to accept human input only at its boundary: the message
went to ``orchestrator.SubmitUserPrompt``, queued behind the turn in flight, and
started a NEW turn once that one finished. For a chat that is right. For someone
watching an agent work it is not — by the time the correction lands, the work it
was about is finished, and the worker has to be talked out of what it just did
instead of never doing it.

Worse, the only mid-turn voice was the mentor's. A human wanting to redirect the
worker had to wait for a supervisor to paraphrase them at the next turn boundary.
The mentor is a supervisor, not a switchboard.

So this op carries the human's words, verbatim, to the worker's own session.

Delivery
--------

1. Runner in the registry and a leg being driven → written straight onto the
   session's stdin. The worker reads it inside the work in progress.
2. Runner present, its legs under way, but none live right now (the mentor is
   reviewing, a steer is being prepared) → held in ``HumanDirectiveRegistry``
   for the next leg, where the review-steer loop delivers it BEFORE any mentor
   correction.
3. No runner, or a turn whose legs have not started → reported as
   neither-delivered-nor-queued so the caller submits it as a fresh turn, which
   is then the correct thing to do.

Why case 3 includes "legs not started"
--------------------------------------

``queued_for_next_leg`` is a PROMISE that a next leg will read the message, and
the caller treats it as delivery. A turn parked in the sign-in gate has no legs
and may never get any — the gate returns before every drain site. Promising
there meant the workflow dropped the message from its own queue while the agent
held it in memory until the turn died: the user's words vanished with no turn
and no trace (observed live 2026-08-18, task 0b5ef2ec). The agent may only
promise what it is in a position to keep.

The human's words are never dropped on any of the three paths: a correction that
silently evaporates is worse than one that arrives late.
"""
from __future__ import annotations

from dataclasses import dataclass

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    InterjectRequest,
    InterjectResponse,
)

from council_agent.turn.context import (
    HeldDirective,
    HumanDirectiveRegistry,
    LegsStartedRegistry,
    RunnerRegistry,
)

logger = structlog.get_logger(__name__)


@dataclass
class InterjectOutcome:
    response: InterjectResponse
    error: str = ""


def _make_outcome(error: str) -> InterjectOutcome:
    return InterjectOutcome(InterjectResponse(), error=error)


async def interject(
    request: InterjectRequest,
    *,
    runner_registry: RunnerRegistry,
    human_directives: HumanDirectiveRegistry,
    legs_started: LegsStartedRegistry | None = None,
) -> InterjectOutcome:
    """Deliver ``content`` to the turn identified by ``prompt_request_id``."""
    if not request.prompt_request_id:
        return _make_outcome("prompt_request_id is required")
    if not request.content.strip():
        return _make_outcome("content is required")

    runner = runner_registry.get(request.prompt_request_id)
    if runner is None:
        # The turn ended between the human pressing enter and this arriving.
        # Not an error — the caller's fallback (submit a new turn) is exactly
        # right once there is no work in progress to speak into.
        logger.info(
            "Interject: no in-flight turn — caller should submit a new one",
            prompt_request_id=request.prompt_request_id,
        )
        return InterjectOutcome(InterjectResponse())

    if legs_started is not None and request.prompt_request_id not in legs_started:
        # The turn is registered but has not reached its runner legs — it is
        # still in a gate that can return without running anything (dead Claude
        # credentials waiting on a sign-in card). Nothing here will ever read a
        # held directive, so claiming one would be a promise we cannot keep.
        logger.info(
            "Interject: turn has not started its legs — leaving it to the "
            "caller's queue",
            prompt_request_id=request.prompt_request_id,
        )
        return InterjectOutcome(InterjectResponse())

    try:
        delivered = await runner.interject(request.content)
    except Exception as exc:  # noqa: BLE001 — defensive, mirrors cancel_turn
        return _make_outcome(
            f"runner.interject raised: {type(exc).__name__}: {exc}",
        )

    if delivered:
        logger.info(
            "Interject: delivered into the live turn",
            prompt_request_id=request.prompt_request_id,
        )
        return InterjectOutcome(InterjectResponse(delivered_live=True))

    human_directives.setdefault(request.prompt_request_id, []).append(
        HeldDirective(
            prompt_request_id=request.message_prompt_request_id,
            content=request.content,
        ),
    )
    logger.info(
        "Interject: held for the next leg (no live leg to speak into)",
        prompt_request_id=request.prompt_request_id,
        held=len(human_directives[request.prompt_request_id]),
    )
    return InterjectOutcome(InterjectResponse(queued_for_next_leg=True))


__all__ = ["InterjectOutcome", "interject"]
