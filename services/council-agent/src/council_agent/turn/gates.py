"""What a turn passes before any leg runs; each gate either lets it through or ends it."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    PromptEvent,
    RunPromptRequest,
    RunPromptResponse,
    TokenUsage,
    TurnCompleteEvent,
)
from claude_bridge.config import BridgeSettings
from claude_bridge.runner_protocol import Runner

from council_agent.runner_factory import UnknownProviderError, build_runner_for_workspace
from council_agent.task_id_validation import validate_task_id
from council_agent.turn.context import (
    DEFER_SIGN_IN_IN_PROGRESS,
    RunPromptOutcome,
    Turn,
    _make_outcome,
    drain_undelivered,
)
from council_agent.turn.events import _serialize_event, _TurnState

logger = structlog.get_logger(__name__)


def validate_request(request: RunPromptRequest, work_dir: Path) -> Path | str:
    """The task's stand directory, or why the request cannot run."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return task_id_err
    # Provider before message: provider/task_id failures are operator
    # misconfiguration; an empty message is user-side.
    if not request.provider:
        return "provider is required"
    if not request.message:
        return "message is required"
    # Path-traversal guard — same pattern as exec.py / suggest_commit.
    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return (
            f"refusing to spawn runner: target path {target_dir} resolved "
            f"outside work_dir {work_dir_resolved}"
        )
    if not target_dir.exists():
        return f"task directory does not exist: {target_dir}"
    return target_dir


@dataclass(frozen=True)
class RunnerSource:
    """Where the turn's runner comes from.

    ``provider`` is the dispatcher's PERSISTENT per-task runner — one control-protocol
    claude session spanning all the task's turns, no respawn, no --resume; the dispatcher
    closes it on task teardown. Without one, ``builder`` builds a runner for this RPC only.
    """

    provider: Callable[..., Runner] | None
    builder: Callable[..., tuple[Runner, Any]] | None


def build_runner(
    request: RunPromptRequest,
    settings: BridgeSettings,
    source: RunnerSource,
    mentor_triage: Callable[..., Any] | None,
) -> Runner | str:
    """The turn's runner, or why none could be built — the factory's errors become
    the outcome's error rather than an unhandled exception higher up."""
    try:
        if source.provider is not None:
            return source.provider(
                task_id=request.task_id,
                provider=request.provider,
                model=request.model,
                settings=settings,
                mentor_triage=mentor_triage,
            )
        builder = source.builder or build_runner_for_workspace
        runner, _router = builder(
            provider=request.provider, model=request.model, settings=settings, log=logger,
        )
    except UnknownProviderError as exc:
        return str(exc)
    except (ValueError, TypeError) as exc:
        return f"runner construction failed: {exc}"
    return runner


def refuse_redelivery(request: RunPromptRequest, request_id: str, runners: dict[str, Runner]) -> str:
    """Why a RunPrompt for a request_id already in flight must not start a second worker.

    It is a REDELIVERY, not a new turn: the dispatch is a Temporal activity with a 10 s
    heartbeat timeout awaiting a turn that runs for minutes, and a late heartbeat retries
    it under the SAME request_id. A second worker would put two agents in one task stand
    editing the same files (observed live 2026-08-05 on task ddc545bb). The first turn is
    still streaming under this id, so the caller loses nothing; and the agent is the only
    party that knows a turn is already running.
    """
    if request_id not in runners:
        return ""
    logger.warning(
        "RunPrompt: a turn is already running for this request_id — "
        "refusing the redelivery instead of starting a second worker",
        task_id=request.task_id, request_id=request_id,
    )
    return f"a turn is already in flight for request_id={request_id}"


async def reauth_gate(turn: Turn) -> RunPromptOutcome | None:
    """End the turn here when its Claude credentials are dead; None lets it run.

    Dead credentials (token expired AND no refresh token) block BOTH the mentor's AUGMENT
    and the worker. The chat-link sign-in card is surfaced HERE, once, before anything
    spawns ``claude``: the mentor's output is collected internally, not streamed, so a
    card raised there would go into a void and deadlock the turn. ``needs_reauth`` /
    ``drive_chat_reauth`` are claude-only (OAuth), duck-typed so Codex / Gemini are
    unaffected. On success the creds file holds a fresh token and the turn runs.
    """
    needs_reauth = getattr(turn.runner, "needs_reauth", None)
    drive_reauth = getattr(turn.runner, "drive_chat_reauth", None)
    if not (callable(needs_reauth) and callable(drive_reauth) and needs_reauth()):
        return None
    sign_in_elsewhere = await _show_the_sign_in_card(turn, drive_reauth)
    if not needs_reauth():
        return None
    # Both exits return before the turn's shared cleanup, so they clean up after
    # themselves. It matters more than it looks: a deferred turn is re-dispatched under
    # the SAME request_id, and a leaked registry entry makes the redelivery guard refuse
    # that re-dispatch — the prompt would then wait out its whole window and never run.
    if sign_in_elsewhere:
        return _defer_behind_another_sign_in(turn)
    return await _end_without_a_leg(turn)


async def _show_the_sign_in_card(turn: Turn, drive_reauth: Callable[[], Any]) -> bool:
    """Stream the sign-in card; True when a card is already open in ANOTHER turn."""
    reauth_state = _TurnState()
    sign_in_elsewhere = False
    notices = turn.ledgers.notices
    async for reauth_msg in cast("Any", drive_reauth()):
        if (
            cast("Any", reauth_msg).get("type") == "warning"
            and cast("Any", reauth_msg).get("code") == "reauth_in_progress"
        ):
            sign_in_elsewhere = True
            # Every 30 s this turn is offered again and lands right here.
            # The person already knows why it is waiting; say it once.
            if notices is not None:
                if turn.request_id in notices:
                    continue
                notices.add(turn.request_id)
        reauth_evt = _serialize_event(
            reauth_msg, request_id=turn.request_id, state=reauth_state,
            now_unix_nanos=turn.now,
        )
        if reauth_evt is not None:
            await turn.send(AgentMessage(prompt_event=reauth_evt))
    return sign_in_elsewhere


def _defer_behind_another_sign_in(turn: Turn) -> RunPromptOutcome:
    """Nothing ran, and "turn complete" would be a lie that also eats the user's message:
    Council holds the prompt and re-dispatches it once the sign-in settles."""
    logger.info(
        "RunPrompt: deferring the turn — a sign-in card is open elsewhere",
        task_id=turn.request.task_id, request_id=turn.request_id,
    )
    turn.ledgers.runners.pop(turn.request_id, None)
    return RunPromptOutcome(
        RunPromptResponse(
            deferred_reason=DEFER_SIGN_IN_IN_PROGRESS,
            undelivered_messages=drain_undelivered(turn),
        ),
    )


async def _end_without_a_leg(turn: Turn) -> RunPromptOutcome:
    """The sign-in did not complete (it timed out, or every attempt was refused): running
    the doomed mentor and worker would only fail auth. Terminalize so the UI settles; the
    person re-sends after signing in."""
    await turn.send(AgentMessage(prompt_event=PromptEvent(
        request_id=turn.request_id,
        at_unix_nanos=turn.now(),
        turn_complete=TurnCompleteEvent(
            # No leg ran: the sign-in stopped the turn before the runner did.
            session_id="", duration_ms=0, usage=TokenUsage(),
        ),
    )))
    turn.ledgers.runners.pop(turn.request_id, None)
    return _make_outcome("", drain_undelivered(turn))
