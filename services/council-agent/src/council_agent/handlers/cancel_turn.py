"""``CancelTurn`` op handler (P6.5, T6.10.b).

Stops the in-flight runner subprocess for a workspace ``RunPrompt``
turn.  Triggered by the UI's Stop button (T6.9 ChatInputArea) routed
through orchestrator.CancelTurn signal.

Wire flow
---------

Council → Agent ``RpcRequest.cancel_turn`` arrives at the dispatcher
with the ``prompt_request_id`` of the active RunPrompt op.  The
handler:

  1. Looks up the runner via ``runner_registry[prompt_request_id]``.
     If absent the turn already finished — return ``was_running=False``
     (idempotent: late cancels arrive after natural completion all
     the time when the user clicks Stop just as the turn ends).
  2. Awaits ``runner.cancel()`` — runner-side semantics SIGTERM the
     subprocess with a short grace window before SIGKILL.
  3. Returns ``was_running=True`` even when the runner reports the
     subprocess was already gone — the registry-presence is the
     authoritative signal, the subprocess state is incidental.

Note that the run_prompt handler's own ``finally`` block ALSO drops
the runner from the registry and calls ``cancel()`` — both paths are
idempotent so concurrent cleanups are safe.
"""
from __future__ import annotations

from dataclasses import dataclass

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    CancelTurnRequest,
    CancelTurnResponse,
)

from council_agent.turn.context import RunnerRegistry

logger = structlog.get_logger(__name__)


@dataclass
class CancelTurnOutcome:
    response: CancelTurnResponse
    error: str = ""


def _make_outcome(error: str) -> CancelTurnOutcome:
    return CancelTurnOutcome(CancelTurnResponse(), error=error)


async def cancel_turn(
    request: CancelTurnRequest,
    *,
    runner_registry: RunnerRegistry,
) -> CancelTurnOutcome:
    """Cancel the in-flight runner for ``prompt_request_id``.

    The live mentor steers IN-STREAM (parallel watcher → boundary deny), so there
    is no post-turn loop to abandon: a cancel during the turn kills the worker
    subprocess via ``runner.cancel`` (the worker stream then ends and the background
    mentor evaluator is stopped in run_prompt's ``finally``).
    """
    if not request.prompt_request_id:
        return _make_outcome("prompt_request_id is required")

    runner = runner_registry.get(request.prompt_request_id)
    if runner is None:
        # No active worker subprocess — a late cancel after natural completion
        # (the user clicked Stop just as the turn ended). Idempotent no-op.
        logger.info(
            "CancelTurn: no active runner — late cancel ignored",
            prompt_request_id=request.prompt_request_id,
        )
        return CancelTurnOutcome(CancelTurnResponse(was_running=False))

    try:
        await runner.cancel()
    except Exception as exc:  # noqa: BLE001 — defensive
        # Cancel raised — surface as error rather than was_running=True:
        # we don't actually know whether the subprocess died.  UI sees
        # the error bubble; orchestrator's signal handler can retry or
        # surface to the operator.
        return _make_outcome(
            f"runner.cancel raised: {type(exc).__name__}: {exc}"
        )

    logger.info(
        "CancelTurn: delivered",
        prompt_request_id=request.prompt_request_id,
    )
    return CancelTurnOutcome(CancelTurnResponse(was_running=True))


__all__ = ["CancelTurnOutcome", "cancel_turn"]
