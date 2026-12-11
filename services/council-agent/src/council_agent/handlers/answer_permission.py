"""``AnswerPermission`` op handler (P6.5, T6.10.b).

Routes a UI-side approve/deny decision to the in-flight runner that
emitted the original ``permission_request`` event during a workspace
``RunPrompt`` turn.

Wire flow
---------

Council → Agent ``RpcRequest.answer_permission`` arrives at the
dispatcher with the ``prompt_request_id`` of the active RunPrompt op
and the ``request_id`` minted by the runner for the specific
permission gate.  The handler:

  1. Looks up the runner via ``runner_registry[prompt_request_id]``.
     If absent the turn already finished / never started — return
     ``delivered=False`` (signal-style: idempotent absent stale envelopes).
  2. Validates ``decision`` is "allow" or "deny" — otherwise returns
     a non-empty ``error`` (caller's bug; orchestrator's gRPC layer
     should have caught it but defence in depth is cheap).
  3. Awaits ``runner.answer_permission(request_id, decision)`` —
     runner-side semantics handle the late-reply case (``answer_*`` is
     idempotent + late-tolerant per :class:`Runner` protocol contract).
  4. Returns ``delivered=True`` on success, ``delivered=False`` if the
     runner reported no matching pending permission.
"""
from __future__ import annotations

from dataclasses import dataclass

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AnswerPermissionRequest,
    AnswerPermissionResponse,
)

from council_agent.turn.context import RunnerRegistry

logger = structlog.get_logger(__name__)


_ALLOWED_DECISIONS = frozenset({"allow", "deny"})


@dataclass
class AnswerPermissionOutcome:
    response: AnswerPermissionResponse
    error: str = ""


def _make_outcome(error: str) -> AnswerPermissionOutcome:
    return AnswerPermissionOutcome(AnswerPermissionResponse(), error=error)


async def answer_permission(
    request: AnswerPermissionRequest,
    *,
    runner_registry: RunnerRegistry,
) -> AnswerPermissionOutcome:
    """Deliver a UI permission decision to the in-flight runner."""
    if not request.prompt_request_id:
        return _make_outcome("prompt_request_id is required")
    if not request.request_id:
        return _make_outcome("request_id is required")
    if request.decision not in _ALLOWED_DECISIONS:
        return _make_outcome(
            f"invalid decision: {request.decision!r} — must be one of "
            f"{sorted(_ALLOWED_DECISIONS)}"
        )

    runner = runner_registry.get(request.prompt_request_id)
    if runner is None:
        # No active turn for this prompt_request_id — late reply (turn
        # already finished, agent restarted, …).  Surface as
        # delivered=False rather than error: caller can decide whether
        # the staleness is worth flagging in the UI.
        logger.info(
            "AnswerPermission: no active runner — late reply ignored",
            prompt_request_id=request.prompt_request_id,
            request_id=request.request_id,
        )
        return AnswerPermissionOutcome(AnswerPermissionResponse(delivered=False))

    try:
        await runner.answer_permission(request.request_id, request.decision)
    except NotImplementedError as exc:
        # Runner protocol declares answer_permission but the concrete
        # runner (e.g. ClaudeCodeRunner before T7.2.f) may not have
        # wired it up.  Surface explicitly so the UI sees the boundary.
        return _make_outcome(
            f"runner does not implement answer_permission: {exc}"
        )
    except Exception as exc:  # noqa: BLE001 — defensive
        return _make_outcome(
            f"runner.answer_permission raised: {type(exc).__name__}: {exc}"
        )

    logger.info(
        "AnswerPermission: delivered",
        prompt_request_id=request.prompt_request_id,
        request_id=request.request_id,
        decision=request.decision,
    )
    return AnswerPermissionOutcome(AnswerPermissionResponse(delivered=True))


__all__ = ["AnswerPermissionOutcome", "answer_permission"]
