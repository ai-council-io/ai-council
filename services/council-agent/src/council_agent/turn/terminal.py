"""How a turn that reached its legs ends: one terminal frame, and its ledgers let go.

ADR-043 I3: the persisted terminal row is the completion oracle, so a turn owes exactly
one ``turn_complete`` or ``error`` on every path out — the normal end, a raised runner,
and an exit nobody planned (a cancellation).
"""
from __future__ import annotations

import contextlib
import traceback

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    ErrorEvent,
    PromptEvent,
    RunPromptResponse,
    TurnCompleteEvent,
)

from council_agent.turn.context import RunPromptOutcome, Turn, _make_outcome, drain_undelivered
from council_agent.turn.events import _output_tokens, _take_unrecorded

logger = structlog.get_logger(__name__)


def _turn_complete(turn: Turn) -> AgentMessage:
    """The turn's terminal, carrying the tokens of every leg no event has carried yet."""
    return AgentMessage(prompt_event=PromptEvent(
        request_id=turn.request_id,
        at_unix_nanos=turn.now(),
        turn_complete=TurnCompleteEvent(
            session_id=turn.state.session_id,
            duration_ms=turn.state.duration_ms,
            usage=_take_unrecorded(turn.state),
        ),
    ))


async def terminalize(turn: Turn) -> None:
    """Terminalize — here, once, at the end of the whole supervised turn.

    The normal path: every runner leg's own ``turn_complete`` was held back
    (``defer_terminal``), so the row the UI reads as "done" lands when the turn is done,
    carrying the totals of the worker turn AND every steer round. Also the backstop for a
    last leg that ended with no terminal at all (a worker that exited silently). Not
    after an error: an error IS terminal, and nothing re-drives the worker after one.
    """
    state = turn.state
    if state.terminal_emitted or state.error_emitted:
        return
    logger.info(
        "RunPrompt: terminalizing the turn",
        task_id=turn.request.task_id,
        events_emitted=state.events_emitted,
        deferred=state.defer_terminal,
        runner_terminal_seen=state.runner_terminal_seen,
    )
    try:
        await turn.send(_turn_complete(turn))
        state.terminal_emitted = True
    except Exception:  # noqa: BLE001 — best-effort terminalization
        logger.warning(
            "RunPrompt: failed to emit synthetic turn_complete",
            task_id=turn.request.task_id, exc_info=True,
        )


async def fail_turn(turn: Turn, exc: Exception) -> RunPromptOutcome:
    """The runner raised: an ``ErrorEvent`` for the UI's stream AND the same error in the
    outcome for the orchestrator's activity — streaming and signal-only consumers are
    different and should not have to merge views."""
    error_text = f"runner raised: {type(exc).__name__}: {exc}"
    logger.warning(
        "RunPrompt: runner raised — emitting ErrorEvent + terminal error",
        task_id=turn.request.task_id,
        provider=turn.request.provider,
        error=error_text,
        traceback=traceback.format_exc(),
    )
    try:
        await turn.send(AgentMessage(prompt_event=PromptEvent(
            request_id=turn.request_id,
            at_unix_nanos=turn.now(),
            error=ErrorEvent(message=error_text, code="runner_failed"),
        )))
        # An error IS a terminal; recording it keeps the way out from adding a
        # second — a turn that ends twice reports a failure and then a success.
        turn.state.error_emitted = True
    except Exception as send_exc:  # noqa: BLE001 — best-effort emit
        logger.warning(
            "RunPrompt: failed to emit ErrorEvent — stream may be closed",
            task_id=turn.request.task_id, error=str(send_exc),
        )
    return _make_outcome(error_text, drain_undelivered(turn))


async def release_turn(turn: Turn) -> None:
    """Let go of a turn on every path out, after its legs. Idempotent.

    The mentor's persistent SESSION lives on the holder and spans the task, so only the
    per-turn supervisor is closed. A persistent per-task runner MUST survive the RPC (the
    dispatcher closes it on task teardown); only a runner built for this RPC is
    cancelled, as a safety net for an iterator abandoned mid-flight.
    """
    await _terminalize_on_the_way_out(turn)
    _release_ledgers(turn)
    # The ledger must not outlive the turn that owns it: exits that returned already
    # drained it, the normal end reads this, and a cancelled turn at least lets it go.
    turn.undelivered = drain_undelivered(turn)
    if turn.supervisor is not None:
        await turn.supervisor.aclose()
    if turn.mentor_holder is not None:
        turn.mentor_holder.supervisor = None
    if not turn.persistent:
        try:
            await turn.runner.cancel()
        except Exception as cancel_exc:  # noqa: BLE001 — defensive
            logger.warning(
                "RunPrompt: runner.cancel() raised on cleanup",
                task_id=turn.request.task_id, error=str(cancel_exc),
            )


async def _terminalize_on_the_way_out(turn: Turn) -> None:
    """The turn owes a terminal its normal path did not get to send: an exit between the
    runner's own terminal (held back) and ``terminalize``. Holding the frame was a promise
    to send it later; one kept only on the happy path strands the UI."""
    state = turn.state
    if state.terminal_emitted or state.error_emitted:
        return
    logger.warning(
        "RunPrompt: terminalizing on the way out — the turn left its "
        "normal path still owing a terminal",
        task_id=turn.request.task_id, events_emitted=state.events_emitted,
    )
    with contextlib.suppress(Exception):
        await turn.send(_turn_complete(turn))
        state.terminal_emitted = True


def _release_ledgers(turn: Turn) -> None:
    ledgers = turn.ledgers
    ledgers.runners.pop(turn.request_id, None)
    if ledgers.legs_started is not None:
        ledgers.legs_started.discard(turn.request_id)
    if ledgers.notices is not None:
        # It ran: whatever it was waiting for is over, so a FUTURE wait under this
        # id gets to explain itself again.
        ledgers.notices.discard(turn.request_id)


def completed_outcome(turn: Turn) -> RunPromptOutcome:
    state = turn.state
    logger.info(
        "RunPrompt: turn completed",
        task_id=turn.request.task_id,
        provider=turn.request.provider,
        session_id=state.session_id or "(no session)",
        tokens_reported=state.usage.reported,
        output_tokens=_output_tokens(state.usage),
        duration_ms=state.duration_ms,
        events_emitted=state.events_emitted,
        error_emitted=state.error_emitted,
    )
    return RunPromptOutcome(
        RunPromptResponse(
            session_id=state.session_id,
            usage=state.usage,
            duration_ms=state.duration_ms,
            final_text="".join(state.final_text_parts),
            undelivered_messages=turn.undelivered,
        ),
    )
