"""Driving the worker's runner through the legs of one turn."""
from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    PromptEvent,
    WarningEvent,
)

from council_agent.turn.context import Turn
from council_agent.turn.events import (
    _feed_supervisor,
    _is_retryable_auth_failure,
    _narration_as_text,
    _serialize_event,
    _stderr_says_session_missing,
    _TurnState,
)

if TYPE_CHECKING:
    from claude_bridge.protocol import ServerMessage

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Leg:
    """One drive of the runner within a turn."""

    resume_session_id: str | None
    # None: the worker's message (the person's words plus AUGMENT's guidance).
    message: str | None = None
    permission_mode: str = ""
    # Hold the leg's events back until it produces real content (``_flushes``).
    buffered: bool = False
    # No retry follows this leg, so nothing it held may be discarded.
    final: bool = False


async def drive_leg(turn: Turn, leg: Leg) -> None:
    """Drive ``runner.run_turn`` once and forward each event to ``send``.

    A buffered leg hides a first attempt that a retry will replace: a stale ``--resume``
    (the session is gone locally or server-side), or an Anthropic 401 on the first
    inference call (the OAuth-refresh race at token expiry). The person then sees only
    the attempt that worked. A buffer still held when the stream ends is flushed unless a
    retry will replay the turn — always on a ``final`` leg.
    """
    buffer: list[AgentMessage] | None = [] if leg.buffered else None
    async for msg in _leg_stream(turn, leg):
        out = _event_of(turn, msg)
        if out is None:
            continue
        if buffer is None:
            await _forward(turn, [out])
            continue
        buffer.append(out)
        if _flushes(turn.state, msg):
            await _forward(turn, buffer)
            buffer = None
    if buffer and not _will_retry(turn, leg):
        await _forward(turn, buffer)


def _leg_stream(turn: Turn, leg: Leg) -> AsyncIterator[ServerMessage]:
    """The worker's own turn, streamed to the person watching it in the workspace chat.

    A refusal here is the worker declining out loud, which the person must see verbatim
    — nothing judges this text before it reaches them (HUMAN_STREAM).
    """
    return _narration_as_text(turn.runner.run_turn(
        message=turn.worker_message if leg.message is None else leg.message,
        project_path=str(turn.target_dir),
        session_id=leg.resume_session_id,
        mcp_config_path=turn.request.mcp_config_path,
        attachment_paths=turn.attachment_paths,
        system_prompt_override=turn.request.system_prompt_override,
        permission_mode_override=leg.permission_mode,
    ))


def _event_of(turn: Turn, msg: ServerMessage) -> AgentMessage | None:
    if turn.supervisor is not None:
        _feed_supervisor(turn.supervisor, msg)
    evt = _serialize_event(
        msg, request_id=turn.request_id, state=turn.state, now_unix_nanos=turn.now,
    )
    return AgentMessage(prompt_event=evt) if evt is not None else None


def _flushes(state: _TurnState, msg: ServerMessage) -> bool:
    """Whether a buffered leg starts streaming at this event.

    At the first REAL content (``state.produced_output``: text, thinking, tool,
    turn_complete) — not at ``session_started`` alone, which the Claude CLI emits and then
    401s on the first inference call with no content; flushing there leaked the doomed
    attempt's frames before the auto-retry (2026-05-28 regression).

    And at an interactive prompt (``question_raised`` / ``permission_request``): the turn
    is BLOCKED awaiting the human, never reaches ``produced_output``, and buffering it
    would deadlock — the UI never sees the card. This is how the chat-link re-auth card,
    emitted before ``session_started``, reaches the UI.
    """
    msg_type = msg.get("type") if isinstance(msg, dict) else None
    return state.produced_output or msg_type in ("question_raised", "permission_request")


async def _forward(turn: Turn, messages: list[AgentMessage]) -> None:
    for m in messages:
        await turn.send(m)
        turn.state.events_emitted += 1


def _will_retry(turn: Turn, leg: Leg) -> bool:
    """Whether the caller will replay this leg without ``--resume``, so what it held may
    be discarded: the local resume file is gone (stderr), or the resumed conversation is
    gone server-side (401s, Finding #2). Any other failure must reach the UI."""
    stderr = getattr(turn.runner, "last_stderr", "") or ""
    return (not leg.final) and (
        _stderr_says_session_missing(stderr) or _is_retryable_auth_failure(turn.state)
    )


async def run_worker_leg(turn: Turn) -> None:
    """The worker's first leg, run once more on a fresh session when it never got started.

    Always buffered: a fresh session can hit the OAuth-refresh-race 401 on its first
    inference call just as a ``--resume`` can, and needs the same swallow-and-retry. The
    buffer flushes at the first content, so the success path adds no latency.
    """
    await drive_leg(turn, Leg(
        turn.request.session_id or None,
        permission_mode=turn.permission_mode,
        buffered=True,
    ))
    probe = _retry_probe(turn)
    if probe:
        await _retry_on_a_fresh_session(turn, probe)


# The two probes, and why ``state.session_id`` is the right signal for one and not the other:
#   * stderr "No conversation found with session ID" — the persisted ``task.session_id``
#     names a conversation file that is not on the VM (an aborted earlier run, a VM
#     rebuild). The runner then emits neither ``session_started`` nor ``turn_complete``, so
#     an empty ``state.session_id`` is authoritative — and stricter than
#     ``events_emitted == 0``, which runner-core's synthetic rc=1 error event would trip.
#   * Anthropic-side 401s (``api_retry_401`` warnings, or a terminal ``claude_error`` 401/403)
#     — the resumed conversation is gone server-side. Here the CLI still emits a synthetic
#     ``result`` echoing the resumed id, which sets ``state.session_id`` although no session
#     opened, so ``_is_retryable_auth_failure`` decides instead.
# api-gateway picks up the retry's new session_id and overwrites the stale row.
def _retry_probe(turn: Turn) -> str:
    """Which probe calls for a fresh retry of the first attempt; "" when none does."""
    state = turn.state
    stderr = getattr(turn.runner, "last_stderr", "") or ""
    stale_session_missing = not state.session_id and _stderr_says_session_missing(stderr)
    if not (stale_session_missing or _is_retryable_auth_failure(state)):
        return ""
    if _stderr_says_session_missing(stderr):
        return "stderr"
    if state.auth_401_retries >= 1:
        return "api_retry_401_resume" if turn.request.session_id else "api_retry_401_fresh"
    return f"terminal_claude_error_{state.last_error_code or 'unknown'}"


async def _retry_on_a_fresh_session(turn: Turn, probe: str) -> None:
    logger.warning(
        "RunPrompt: retryable first-attempt failure — retrying",
        task_id=turn.request.task_id,
        provider=turn.request.provider,
        resume_session_id=turn.request.session_id or "(fresh)",
        first_attempt_events=turn.state.events_emitted,
        first_attempt_error_emitted=turn.state.error_emitted,
        first_attempt_auth_401_retries=turn.state.auth_401_retries,
        stale_probe=probe,
    )
    # The retry's terminal and the turn's closing log reflect the second attempt only —
    # but it is still the same TURN, which may have legs to go after it and keeps
    # holding its terminal for them.
    turn.state = _TurnState(defer_terminal=turn.state.defer_terminal)
    await _fresh_runner(turn)
    await drive_leg(turn, Leg(
        None,
        message=await _with_the_recovery_brief(turn),
        # The same permission mode as the first attempt: a mutating task re-plans in PLAN
        # mode, so the retry cannot skip the mentor's triage of the plan.
        permission_mode=turn.permission_mode,
        buffered=True,
        final=True,
    ))


async def _fresh_runner(turn: Turn) -> None:
    """Rebuild a persistent runner: its control-protocol subprocess died on the bad
    --resume and cannot be revived; re-driving it yields 0 events again.

    Without a resetter the SAME runner is re-driven, which is safe for exactly one kind
    of caller: a test whose runner is an in-memory fake. A runner backed by a real
    subprocess would get the user's message written into a dead stdin
    (``ConnectionResetError``, one full-suite run in two on 2026-08-22). A test that
    drives a real vendor process through this retry passes ``runner_provider`` +
    ``runner_resetter``, as dispatcher.py does — see
    tests/unit/test_council_agent/test_run_prompt_real_runner.py::_PersistentRunners.
    """
    if not (turn.persistent and turn.runner_resetter is not None):
        return
    turn.runner = await turn.runner_resetter(
        task_id=turn.request.task_id,
        provider=turn.request.provider,
        model=turn.request.model,
        settings=turn.settings,
        mentor_triage=turn.mentor_triage,
    )
    turn.ledgers.runners[turn.request_id] = turn.runner


async def _with_the_recovery_brief(turn: Turn) -> str | None:
    """The retry's message: the worker's message after the brief Council sent for this
    moment, announced in the chat — or None (the worker's message) when there is none.

    The retry runs on an EMPTY conversation, and on a "continue" the bare prompt is one
    word. On 2026-08-21 an agent in this state found another task's plan on the
    filesystem and built that instead; the drop lived in a server log, so it cost two
    days to notice.
    """
    brief = turn.request.session_recovery_brief
    if not brief:
        return None
    await _emit_session_recovery_notice(
        send=turn.send, request_id=turn.request_id, brief=brief, now_unix_nanos=turn.now,
    )
    return f"{brief}\n\n---\n\n{turn.worker_message}"


async def deliver_held_words(turn: Turn, announcement: str) -> bool:
    """Drive the worker with what the human said between legs; False when nothing is held.

    The mentor is TOLD, not bypassed: its next verdict must judge the worker against an
    instruction it heard, not one it never did.
    """
    held = turn.ledgers.held
    pending = held.pop(turn.request_id, []) if held is not None else []
    if not pending:
        return False
    directive = "\n\n".join(d.content for d in pending)
    if turn.supervisor is not None:
        turn.supervisor.observe_human_directive(directive)
    logger.info(announcement, task_id=turn.request.task_id, messages=len(pending))
    turn.state.terminal_emitted = False
    turn.state.runner_terminal_seen = False
    await drive_leg(turn, Leg(turn.state.session_id, message=directive, final=True))
    return True


async def _emit_session_recovery_notice(
    *,
    send: Callable[[AgentMessage], Awaitable[None]],
    request_id: str,
    brief: str,
    now_unix_nanos: Callable[[], int],
) -> None:
    """Tell the CHAT that the session was lost and the context rebuilt.

    The recovery itself is invisible: the turn restarts, the agent answers, and
    from the transcript it looks like an agent that simply changed direction.
    On 2026-08-21 that is exactly how it read — the drop lived in a server log,
    and a task quietly building another task's feature looked, to the person
    watching, like an agent doing its job.

    A ``warning`` row is persisted like any other event, so it survives reload
    and lands in the transcript at the moment it happened. Best-effort: if the
    notice cannot be sent, the recovery still proceeds — a lost row is worse
    than a silent recovery only until you weigh it against a lost turn.
    """
    lines = brief.count("\n") + 1
    try:
        await send(AgentMessage(prompt_event=PromptEvent(
            request_id=request_id,
            at_unix_nanos=now_unix_nanos(),
            warning=WarningEvent(
                message=(
                    "The previous session for this task could not be resumed, "
                    f"so this turn restarted with no conversation behind it. "
                    f"Context was rebuilt from this task's transcript "
                    f"({lines} lines) and handed to the agent — it may have "
                    "less detail than the lost session had."
                ),
                code="session_recovered_from_transcript",
            ),
        )))
    except Exception:  # noqa: BLE001 — best-effort emit
        logger.warning(
            "RunPrompt: failed to emit the session-recovery notice",
            request_id=request_id, exc_info=True,
        )
