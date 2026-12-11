"""``RunPrompt`` op handler (P6.5, T6.10.b).

The headline op of the workspace chat flow.  Drives the task's
configured vendor-CLI runner (``ClaudeCodeRunner`` /
``CodexRunner`` / ``GeminiCLIRunner`` from claude-bridge runner-core)
for a single user turn.

Wire flow
---------

Council → Agent ``RpcRequest.run_prompt(RunPromptRequest)`` arrives at
the dispatcher.  This handler:

  1. Validates ``task_id`` / ``provider`` / ``message``.
  2. Resolves the task's stand directory (path-traversal-checked).
  3. Loads :class:`BridgeSettings` from env, applies per-task
     ``model`` override.
  4. Builds the matching runner via
     :func:`runner_factory.build_runner_for_workspace`.
  5. Registers the runner instance in ``runner_registry[request_id]``
     so concurrent ``CancelTurn`` / ``AnswerPermission`` /
     ``AnswerQuestion`` ops can route to the same runner.
  6. ``async for msg in runner.run_turn(...)`` — translates each
     :data:`ServerMessage` to a :class:`PromptEvent` (see
     ``council_agent.turn.events._serialize_event``) and sends as
     ``AgentMessage.prompt_event`` mid-flight.
  7. On the runner's terminal ``turn_complete`` event, captures
     ``session_id`` + cost + tokens for the terminal
     ``RpcResponse.run_prompt`` (built by the dispatcher).
  8. ALWAYS removes the runner from ``runner_registry`` and calls
     ``runner.cancel()`` defensively in the finally block — even on
     exception or generator early-exit.

Cancellation semantics
----------------------

External ``CancelTurn`` lookups the runner in the registry and calls
``runner.cancel()`` — that triggers the active subprocess to terminate
with SIGTERM/SIGKILL inside the runner.  The ``run_turn`` async
generator surfaces a final ``error`` event (code=``"cancelled"``) and
exits; this handler's main loop sees the EOF, builds a terminal
``RunPromptResponse`` with ``error="cancelled"``, and finishes.

Failure model
-------------

Any exception during the run is caught at the outermost ``try`` and
surfaced via:
  * one ``ErrorEvent`` frame (so the UI gets a streaming error
    bubble), AND
  * the outcome's ``error`` field (so the dispatcher's terminal
    ``RpcResponse`` carries it).

The two together mean Council sees the same error in two places — the
streaming UI and the workflow's terminal handler — without the agent
having to choose one or the other.

Type safety
-----------

The translation from :data:`ServerMessage` (TypedDict union from
claude-bridge ``protocol.py``) to :class:`PromptEvent` (typed proto
oneof) is done field-by-field in ``turn.events._serialize_event``.  Any
new ``ServerMessage`` variant added in claude-bridge MUST get a branch
there (or be translated before it, as ``turn.events._narration_as_text`` does).
Nothing checks this statically: an unhandled variant reaches the task
chat as a ``unknown_event_type`` warning.

Where the steps live
--------------------

This handler only orders the steps of a turn; each lives in ``council_agent.turn``:
``gates`` (what a turn passes before any leg), ``supervision`` (the live mentor),
``legs`` (driving the worker), ``terminal`` (how a turn ends), and ``context`` (the
``Turn`` every step reads, and the ledgers the dispatcher hands in).
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import structlog
from ai_council_proto.ai_council.agent.v1 import RunPromptRequest
from claude_bridge.config import BridgeSettings
from claude_bridge.runner_protocol import Runner

from council_agent.mentor_supervisor import MentorSupervisorHolder
from council_agent.runner_factory import build_settings
from council_agent.turn.context import (
    DeferralNoticeRegistry,
    HumanDirectiveRegistry,
    Ledgers,
    LegsStartedRegistry,
    RunnerRegistry,
    RunPromptOutcome,
    SendCallback,
    Turn,
    _make_outcome,
)
from council_agent.turn.events import _attachment_paths_for_runner
from council_agent.turn.gates import (
    RunnerSource,
    build_runner,
    reauth_gate,
    refuse_redelivery,
    validate_request,
)
from council_agent.turn.legs import deliver_held_words, run_worker_leg
from council_agent.turn.supervision import (
    declare_unread_augment,
    prepare_supervision,
    review_until_settled,
)
from council_agent.turn.terminal import (
    completed_outcome,
    fail_turn,
    release_turn,
    terminalize,
)

logger = structlog.get_logger(__name__)


async def run_prompt(  # noqa: PLR0913 — the dispatcher's wiring, one keyword per ledger
    request: RunPromptRequest,
    *,
    work_dir: Path,
    send: SendCallback,
    request_id: str,
    runner_registry: RunnerRegistry,
    human_directives: HumanDirectiveRegistry | None = None,
    legs_started: LegsStartedRegistry | None = None,
    deferral_notices: DeferralNoticeRegistry | None = None,
    mentor_holder: MentorSupervisorHolder | None = None,
    settings_factory: Callable[[], BridgeSettings] | None = None,
    runner_builder: Callable[..., tuple[Runner, Any]] | None = None,
    runner_provider: Callable[..., Runner] | None = None,
    runner_resetter: Callable[..., Awaitable[Runner]] | None = None,
    _now_unix_nanos: Callable[[], int] = time.time_ns,
) -> RunPromptOutcome:
    """Drive the configured runner for one workspace turn — see module doc."""
    target_dir = validate_request(request, work_dir)
    if isinstance(target_dir, str):
        return _make_outcome(target_dir)
    settings = (settings_factory or build_settings)()
    mentor_triage = mentor_holder.triage_plan if mentor_holder is not None else None
    runner = build_runner(
        request, settings, RunnerSource(runner_provider, runner_builder), mentor_triage,
    )
    if isinstance(runner, str):
        return _make_outcome(runner)
    refusal = refuse_redelivery(request, request_id, runner_registry)
    if refusal:
        return _make_outcome(refusal)
    return await _run_turn(Turn(
        request=request, request_id=request_id, send=send, work_dir=work_dir,
        target_dir=target_dir, settings=settings, runner=runner,
        ledgers=Ledgers(runner_registry, human_directives, legs_started, deferral_notices),
        mentor_holder=mentor_holder, runner_resetter=runner_resetter,
        now=_now_unix_nanos, persistent=runner_provider is not None,
    ))


async def _run_turn(turn: Turn) -> RunPromptOutcome:
    # Registered BEFORE the first leg so CancelTurn / AnswerPermission frames arriving on
    # the same stream find the runner even before its first event lands.
    turn.ledgers.runners[turn.request_id] = turn.runner
    ended = await reauth_gate(turn)
    if ended is not None:
        return ended
    # Past every gate that can return without running anything: the turn now has legs
    # that will drain held directives, so ``interject`` may promise "the next leg takes it".
    if turn.ledgers.legs_started is not None:
        turn.ledgers.legs_started.add(turn.request_id)
    turn.worker_message = turn.request.message
    # From here every way out lets go of the turn the same way — its runner, its ledgers,
    # the human's held words, the mentor — including an exit before the first leg.
    try:
        ended = await _supervise_and_drive(turn)
    finally:
        await release_turn(turn)
    return ended if ended is not None else completed_outcome(turn)


async def _supervise_and_drive(turn: Turn) -> RunPromptOutcome | None:
    """The turn's mentor and legs; an outcome when it ended early, None when it ran."""
    if turn.mentor_holder is not None:
        halted = await prepare_supervision(turn)
        if halted is not None:
            return halted
    return await _drive_the_legs(turn)


async def _drive_the_legs(turn: Turn) -> RunPromptOutcome | None:
    turn.attachment_paths = _attachment_paths_for_runner(list(turn.request.attachments))
    logger.info(
        "RunPrompt: starting turn",
        task_id=turn.request.task_id,
        provider=turn.request.provider,
        model=turn.request.model or "(default)",
        session_id=turn.request.session_id or "(fresh)",
        message_length=len(turn.request.message),
        attachments=len(turn.request.attachments),
    )
    # A mutating task runs in PLAN mode: the worker presents a plan (ExitPlanMode), the
    # mentor triages it, and on approval the worker executes in the SAME persistent turn.
    turn.permission_mode = "plan" if (turn.supervisor is not None and turn.task_mutates) else ""
    # ALWAYS, and before the first leg: any turn can be re-driven — by the mentor's
    # review, or by the human speaking into it, which nothing predicts in advance.
    turn.state.defer_terminal = True
    try:
        await run_worker_leg(turn)
        # The human's words, first and regardless of supervision: a steer is the
        # mentor's opinion and may be skipped; an instruction from the person may not.
        while not turn.state.last_error_code and await deliver_held_words(
            turn, "RunPrompt: delivering the human's words to the worker",
        ):
            pass
        if turn.supervisor is not None and turn.task_mutates:
            await review_until_settled(turn)
        await declare_unread_augment(turn)
        await terminalize(turn)
        if turn.supervisor is not None:
            await turn.supervisor.aclose()
    except Exception as exc:  # noqa: BLE001 — surface every failure to UI
        return await fail_turn(turn, exc)
    return None


__all__ = ["run_prompt"]
