"""A runner's stream as the turn's ``PromptEvent``s, and the bookkeeping it folds.

Translates the bridge's ``ServerMessage`` dicts, counts each leg's tokens, and decides
whether a first attempt that never produced output may be retried.
"""
from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    ErrorEvent,
    ModelTokens,
    PermissionRequestEvent,
    PromptAttachment,
    PromptEvent,
    QuestionOutcomeEvent,
    QuestionRaisedEvent,
    RateLimitStatusEvent,
    SessionStartedEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    TokenUsage,
    ToolResultEvent,
    ToolStartEvent,
    TurnCompleteEvent,
    WarningEvent,
)
from claude_bridge.protocol import TextDeltaResponse

from council_agent.mentor_supervisor import (
    MentorSupervisor,
)
from council_agent.tool_classification import is_file_write_tool

if TYPE_CHECKING:
    from claude_bridge.protocol import ServerMessage

logger = structlog.get_logger(__name__)


# Stderr probe for the auto-recovery path in the main handler. Matches
# the only failure mode where retrying without --resume is the right
# call (vs. quota / auth / network errors, where retrying would mask
# the real problem). Phrasing comes verbatim from claude CLI; if
# Anthropic ever changes the message we'd rather notice the regression
# in tests than silently stop recovering, hence the literal substring.
_CLAUDE_STALE_SESSION_RE = re.compile(
    r"no conversation found with session id", re.IGNORECASE,
)


def _stderr_says_session_missing(stderr: str) -> bool:
    """Return True when claude's stderr indicates a stale ``--resume`` id."""
    return bool(_CLAUDE_STALE_SESSION_RE.search(stderr))


@dataclass
class _TurnState:
    """Mutable bookkeeping over the streaming loop."""

    session_id: str = ""
    duration_ms: int = 0
    # Every leg's tokens, by model and kind — what ``RunPromptResponse.usage`` reports. A supervised turn
    # spans several runner legs and each reports only its own, so this sums them.
    usage: TokenUsage = field(default_factory=TokenUsage)
    # The legs' tokens no emitted event has carried yet (None: nothing waits). The history sums the
    # tokens of every recorded event (a leg's turn_complete, an error, the deferred terminal), so each
    # token must ride exactly one: a deferred leg's tokens wait here for the terminal that closes the
    # supervised turn.
    unrecorded: TokenUsage | None = None
    # Runner legs that ended with a report of their spend, known or not — what tells "nothing more was
    # spent" (legs ran, all carried) from "nobody knows" (no leg ever ended).
    legs: int = 0
    error_emitted: bool = False
    # A terminal ``turn_complete`` reached the stream this turn. With ``error_emitted``
    # it tells the handler whether the turn already terminalized — a turn that ends
    # with NEITHER (the worker produced zero events) gets a synthetic turn_complete so
    # it is never left non-terminal (which strands the UI: forever-awaiting / live-
    # carried out of order on task switch, never persisted as settled).
    terminal_emitted: bool = False
    # The runner ended THIS invocation with its own ``turn_complete``. Distinct
    # from ``terminal_emitted``, which means a terminal frame actually reached
    # Council: under supervision one supervised turn spans several runner
    # invocations, and only the last of them may terminalize the turn.
    runner_terminal_seen: bool = False
    # Hold the runner's ``turn_complete`` back instead of forwarding it.
    #
    # Set for EVERY turn, and kept by the fresh state of a retried first attempt:
    # any turn can be re-driven — *worker → review → possibly steer → worker
    # again*, or by the human speaking into it — and the runner terminalizes at
    # the end of EVERY leg. The completion oracle is the persisted terminal row
    # (ADR-043 I3), so forwarding the first leg's told the UI — and the human
    # deciding whether to type — that the turn was over while the mentor was
    # still reading and the worker was about to be re-driven (observed
    # 2026-08-05, task ddc545bb: turn_complete 12:53:28, mentor found three
    # defects 12:56:32, worker edited files until 12:58).
    #
    # Safe because the turn's budget lives elsewhere: the gateway's
    # ``TurnSupervisor`` watchdog runs on a clock nothing on this side can stop
    # and writes a terminal itself if supervision never closes.
    defer_terminal: bool = False
    events_emitted: int = 0
    extras: dict[str, Any] = field(default_factory=dict)
    # Finding #2 signal: Anthropic SDK emitted ``api_retry`` events with
    # error_status=401 during this turn.  When this happens with a
    # ``--resume <id>`` arg present AND the runner exits without
    # opening a session, it's a strong indicator that the resumed
    # conversation is gone Anthropic-side; the auto-retry path treats
    # it the same way as the stderr-based stale-session probe.
    auth_401_retries: int = 0
    # Last terminal ``error`` event the runner emitted on this attempt.
    # Captured so the retry decision can match auth-family failures the
    # SDK gave up on without retrying (e.g. 403 ``Request not allowed``
    # observed in the workspace E2E 2026-05-27 — terminal claude_error
    # with NO ``api_retry_*`` warnings preceding it).  See
    # ``_is_retryable_auth_failure``.
    last_error_code: str = ""
    last_error_message: str = ""
    # True once the turn produced *real* assistant output — a
    # ``text_delta`` / ``tool_start`` / ``tool_result`` / ``turn_complete``
    # event.  This is the reliable "did the turn do real work?" signal
    # for the auth-retry guard.  ``session_id`` is NOT reliable: the
    # Claude CLI stamps a session_id onto its init/result envelope even
    # when the very first inference call 401s and the turn produces
    # nothing (observed 2026-05-28 — fresh turn, OAuth token expired,
    # `session_id` populated yet no tokens and only init+error
    # events emitted).
    produced_output: bool = False
    # Concatenated assistant ``text_delta`` content for the turn — returned
    # on ``RunPromptResponse.final_text`` so the mentor/worker orchestration
    # can feed the worker's reply to the mentor and read the mentor's emitted
    # message. Tool calls / thinking are excluded (text only).
    final_text_parts: list[str] = field(default_factory=list)

_AUTH_ERROR_RE = re.compile(r"API Error: (401|403)\b")

# Event types that mean the turn produced real assistant output (vs
# pure connect/metadata/error frames).  A turn that emits any of these
# is past the "failed before doing anything" stage and must not be
# auto-retried.
_CONTENT_EVENT_TYPES = frozenset({
    "text_delta",
    "thinking_delta",
    "tool_start",
    "tool_result",
    "turn_complete",
})


def _is_retryable_auth_failure(state: _TurnState) -> bool:
    """Detect an auth-family failure that warrants a single auto-retry.

    Patterns observed across the 2026-05-27/28 E2E runs — all
    indistinguishable from the user's perspective ("first turn fails,
    same prompt retried manually succeeds"):

    1. **OAuth refresh race (401)** — the first ``claude -p`` after token
       expiry fires its inference with the stale access_token in
       parallel with a refresh; Anthropic 401s the stale call, the
       refresh lands, and the *next* invocation succeeds.  Surfaces
       either as ``api_retry_401`` warnings (counter
       ``auth_401_retries``) or as a terminal ``claude_error`` with
       ``API Error: 401``.
    2. **Terminal 401/403 with no SDK retry** — Claude CLI gives up
       immediately and emits a terminal ``claude_error`` whose message
       carries ``API Error: 401`` / ``403``.

    Guard: ``not state.produced_output`` — retry ONLY a turn that
    produced no real assistant content.  We deliberately do NOT gate on
    ``session_id`` (the CLI sets it even on a 401-on-first-call turn,
    which previously blocked the retry).  A mid-stream auth blip on a
    turn that already streamed text/tool output stays un-retried so we
    never duplicate user-visible content.
    """
    if state.produced_output:
        return False
    if state.auth_401_retries >= 1:
        return True
    # ``_AUTH_ERROR_RE.search`` returns a Match|None, so wrap in bool() to
    # keep the strict-bool return contract.
    return bool(
        state.last_error_code == "claude_error"
        and _AUTH_ERROR_RE.search(state.last_error_message)
    )


#: The kinds a :class:`ModelTokens` counts — summed per model when legs add up.
_TOKEN_KINDS = (
    "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens",
    "cache_creation_five_minute_tokens", "cache_creation_one_hour_tokens", "thinking_tokens",
)


def _token_usage_from_bridge(usage: object) -> TokenUsage:
    """The bridge's ``usage`` dict (``claude_bridge.token_extractors``) as the proto.

    No dict, or ``reported`` false, is a leg whose tokens are unknown — never zeros pretending to be a
    measurement.
    """
    if not isinstance(usage, dict):
        return TokenUsage()
    models = [
        ModelTokens(model=str(m.get("model") or ""), **{k: int(m.get(k) or 0) for k in _TOKEN_KINDS})
        for m in usage.get("models") or [] if isinstance(m, dict)
    ]
    return TokenUsage(models=models, reported=bool(usage.get("reported")))


def _add_usage(total: TokenUsage, leg: TokenUsage, *, all_reported: bool = False) -> TokenUsage:
    """Two spends as one: per model, kind by kind.

    ``reported``: by default once ANY part reported (the turn's whole spend, ``RunPromptResponse``);
    with ``all_reported`` only when EVERY part did — a recorded event that covers an unmeasured leg is a
    spend nobody fully knows, and its row must say so."""
    by_model: dict[str, ModelTokens] = {}
    for part in (*total.models, *leg.models):
        into = by_model.setdefault(part.model, ModelTokens(model=part.model))
        for kind in _TOKEN_KINDS:
            setattr(into, kind, getattr(into, kind) + getattr(part, kind))
    reported = (total.reported and leg.reported) if all_reported else (total.reported or leg.reported)
    return TokenUsage(models=list(by_model.values()), reported=reported)


def _count_leg(state: _TurnState, leg: TokenUsage) -> None:
    state.legs += 1
    state.usage = _add_usage(state.usage, leg)


def _wait_unrecorded(state: _TurnState, leg: TokenUsage) -> None:
    pending = state.unrecorded
    state.unrecorded = leg if pending is None else _add_usage(pending, leg, all_reported=True)


def _take_unrecorded(state: _TurnState, leg: TokenUsage | None = None) -> TokenUsage:
    """The tokens the next recorded event must carry — what waited unrecorded, plus ``leg`` — and the
    wait emptied, so no token rides two events. Nothing waiting is a known zero once a leg has ended,
    and unknown while none has."""
    if leg is not None:
        _wait_unrecorded(state, leg)
    pending, state.unrecorded = state.unrecorded, None
    return pending if pending is not None else TokenUsage(reported=state.legs > 0)


def _error_event(state: _TurnState, msg: Any) -> ErrorEvent:  # noqa: ANN401 — a bridge ErrorResponse
    """The ``error`` event of a failed leg, and the bookkeeping it ends.

    A leg that failed still spent what it spent: the bridge puts it on the error. An error without it is
    not the end of a model leg (a runner that could not start), so it counts no leg."""
    state.error_emitted = True
    state.last_error_message = cast("str", msg.get("message", ""))
    state.last_error_code = cast("str", msg.get("code", ""))
    leg_usage = _token_usage_from_bridge(msg["usage"]) if "usage" in msg else None
    if leg_usage is not None:
        _count_leg(state, leg_usage)
    return ErrorEvent(
        message=state.last_error_message,
        code=state.last_error_code,
        usage=_take_unrecorded(state, leg_usage),
    )


def _output_tokens(usage: TokenUsage) -> int:
    return sum(m.output_tokens for m in usage.models)


def _serialize_event(
    msg: ServerMessage,
    *,
    request_id: str,
    state: _TurnState,
    now_unix_nanos: Callable[[], int] = time.time_ns,
) -> PromptEvent | None:
    """Translate a ``ServerMessage`` to a typed :class:`PromptEvent`.

    Returns ``None`` for ``ServerMessage`` variants that have no
    ``PromptEvent`` analogue (currently just ``session_init`` — that
    type is a chat-level connect event, irrelevant to per-turn
    workspace flow).

    Also folds turn-summary metadata into ``state`` so the caller can
    build the terminal :class:`RunPromptResponse` after the loop.
    """
    msg_type = cast("str", msg.get("type", ""))
    base_kwargs: dict[str, Any] = {
        "request_id": request_id,
        "at_unix_nanos": now_unix_nanos(),
    }

    # Mark that the turn produced real assistant work the moment any
    # content-bearing event lands.  Drives the auth-retry guard
    # (``_is_retryable_auth_failure``) so a turn that actually streamed
    # text/tools is never retried, while a turn that only managed an
    # init + auth error IS.
    if msg_type in _CONTENT_EVENT_TYPES:
        state.produced_output = True

    if msg_type == "session_init":
        # Connect-level event with no per-turn analogue.  Captured in
        # the legacy /ws/claude protocol; workspace flow gets it
        # separately via state-service ``Task.session_id`` and the
        # task-creation API.
        return None

    if msg_type == "session_started":
        state.session_id = cast("str", msg.get("session_id", ""))
        return PromptEvent(
            **base_kwargs,
            session_started=SessionStartedEvent(
                session_id=state.session_id,
                model=cast("str", msg.get("model", "")),
            ),
        )

    if msg_type == "text_delta":
        delta_text = cast("str", msg.get("text", ""))
        # Accumulate for RunPromptResponse.final_text (mentor/worker flow).
        if delta_text:
            state.final_text_parts.append(delta_text)
        return PromptEvent(
            **base_kwargs,
            text_delta=TextDeltaEvent(text=delta_text),
        )

    if msg_type == "thinking_delta":
        return PromptEvent(
            **base_kwargs,
            thinking_delta=ThinkingDeltaEvent(
                text=cast("str", msg.get("text", "")),
            ),
        )

    if msg_type == "tool_start":
        # ``input`` is an arbitrary-shape dict per ServerMessage's
        # TypedDict contract.  Serialise to JSON for the proto wire —
        # the receiving UI parses for display, agent-gateway is just a
        # bytes pipe.  Defer the ``json.dumps`` import to top-level
        # would be cleaner but ``json`` is a stdlib hot-path, lazy
        # imports here would be premature optimisation.
        import json

        tool_input = cast("dict[str, Any]", msg.get("input", {}))
        return PromptEvent(
            **base_kwargs,
            tool_start=ToolStartEvent(
                tool_use_id=cast("str", msg.get("tool_use_id", "")),
                tool=cast("str", msg.get("tool", "")),
                input_json=json.dumps(tool_input, ensure_ascii=False),
            ),
        )

    if msg_type == "tool_result":
        return PromptEvent(
            **base_kwargs,
            tool_result=ToolResultEvent(
                tool_use_id=cast("str", msg.get("tool_use_id", "")),
                content=cast("str", msg.get("content", "")),
                is_error=cast("bool", msg.get("is_error", False)),
            ),
        )

    if msg_type == "turn_complete":
        # Capture turn summary into state so caller builds the
        # terminal RunPromptResponse from it.  The session_id from
        # turn_complete may differ from session_started's value when
        # the runner re-keyed mid-turn; trust the latter (final).
        state.session_id = cast(
            "str", msg.get("session_id", state.session_id),
        )
        state.duration_ms = cast("int", msg.get("duration_ms", 0))
        state.runner_terminal_seen = True
        leg_usage = _token_usage_from_bridge(msg.get("usage"))
        _count_leg(state, leg_usage)
        if state.defer_terminal:
            # The runner leg ended; the supervised TURN has not. The handler
            # emits one terminal after the review-steer loop settles, carrying
            # the tokens of every leg no event has carried — see ``defer_terminal``.
            _wait_unrecorded(state, leg_usage)
            return None
        state.terminal_emitted = True
        return PromptEvent(
            **base_kwargs,
            turn_complete=TurnCompleteEvent(
                session_id=state.session_id,
                duration_ms=state.duration_ms,
                usage=_take_unrecorded(state, leg_usage),
            ),
        )

    if msg_type == "error":
        return PromptEvent(**base_kwargs, error=_error_event(state, msg))

    if msg_type == "warning":
        warning_code = cast("str", msg.get("code", ""))
        # Track Anthropic SDK 401-flavoured retries (Finding #2).  The
        # runner surfaces these via WarningResponse with
        # ``code="api_retry_401"``; we use the counter in the retry
        # branch below to decide whether the runner exit is the
        # stale-resume-flavoured 401 pattern.  Counted but NOT
        # swallowed — the UI still sees the warning bubble so the
        # operator can correlate retries with their prompt.
        if warning_code.startswith("api_retry_401"):
            state.auth_401_retries += 1
        return PromptEvent(
            **base_kwargs,
            warning=WarningEvent(
                message=cast("str", msg.get("message", "")),
                code=warning_code,
            ),
        )

    if msg_type == "rate_limit_status":
        return PromptEvent(
            **base_kwargs,
            rate_limit_status=RateLimitStatusEvent(
                status=cast("str", msg.get("status", "")),
                rate_limit_type=cast("str", msg.get("rate_limit_type", "")),
                resets_at=cast("int", msg.get("resets_at", 0)),
                is_using_overage=cast("bool", msg.get("is_using_overage", False)),
                overage_disabled_reason=cast(
                    "str", msg.get("overage_disabled_reason", ""),
                ),
            ),
        )

    if msg_type == "permission_request":
        return PromptEvent(
            **base_kwargs,
            permission_request=PermissionRequestEvent(
                request_id=cast("str", msg.get("request_id", "")),
                prompt=cast("str", msg.get("prompt", "")),
                destructive=cast("bool", msg.get("destructive", False)),
            ),
        )

    if msg_type == "question_raised":
        return PromptEvent(
            **base_kwargs,
            question_raised=QuestionRaisedEvent(
                question_id=cast("str", msg.get("question_id", "")),
                question=cast("str", msg.get("question", "")),
            ),
        )

    if msg_type == "question_outcome":
        return PromptEvent(
            **base_kwargs,
            question_outcome=QuestionOutcomeEvent(
                question_id=cast("str", msg.get("question_id", "")),
                status=cast("str", msg.get("status", "")),
                message=cast("str", msg.get("message", "")),
            ),
        )

    # Unknown variant — surface as a warning event to the UI rather
    # than silently dropping.  Codifies forward-compat: a new
    # ServerMessage variant added to claude-bridge before this branch
    # is updated still flows through.
    logger.warning(
        "RunPrompt: unknown ServerMessage variant — emitting warning",
        msg_type=msg_type,
    )
    return PromptEvent(
        **base_kwargs,
        warning=WarningEvent(
            message=f"unknown server message type: {msg_type!r}",
            code="unknown_event_type",
        ),
    )


def _attachment_paths_for_runner(
    attachments: list[PromptAttachment],
) -> list[tuple[str, str, str]] | None:
    """Translate proto attachments to the runner protocol's tuple shape."""
    if not attachments:
        return None
    return [
        (a.path, a.mime_type, a.original_filename)
        for a in attachments
    ]


async def _narration_as_text(events: AsyncIterator[ServerMessage]) -> AsyncIterator[ServerMessage]:
    """The runner's stream, with each ``narration`` note as the ``text_delta`` it used to be.

    It is the prose the worker wrote between tool calls, which the API returns as a ``thinking``
    block when the CLI asks for ``thinking.display: "updates"``. The workspace has no separate
    place for such notes, so it gets them exactly as it did while they arrived as text: in the
    chat, in the mentor's view of the turn and in the turn's final text.
    """
    async for msg in events:
        if msg.get("type") == "narration":
            yield TextDeltaResponse(type="text_delta", text=str(msg.get("text", "")))
        else:
            yield msg


def _feed_supervisor(supervisor: MentorSupervisor, msg: ServerMessage) -> None:
    """Forward the worker's replies + the decisions the mentor must judge.

    The feed is deliberately narrow: replies (text/thinking) are context, and two
    kinds of call schedule an evaluation — a FILE-WRITE (Write/Edit/MultiEdit/
    NotebookEdit) and a SUB-AGENT spawn (Agent/Task, forbidden by the solo-execution
    MUST convention and otherwise invisible: a planning turn delegates and writes
    nothing, so a write-only feed would never look). Reads and Bash are NOT fed —
    reads aren't decisions and Bash would churn the mentor on benign read-only
    commands. ``observe_tool_use`` handles the classification, so every tool_start
    goes through it.
    """
    data = cast("dict[str, Any]", msg)
    mtype = data.get("type")
    if mtype in ("text_delta", "thinking_delta"):
        text = data.get("text", "")
        if isinstance(text, str):
            supervisor.observe_reasoning(text)
    elif mtype == "tool_start":
        tool = data.get("tool", "")
        if isinstance(tool, str):
            # Track knowledge-graph consultation (mcp__ai-council__*) so the WATCH can
            # enforce the "use AI Council MCP tools" convention — a worker that edits
            # without ever consulting the graph gets steered. No-op for other tools.
            supervisor.observe_tool_use(tool)
            if is_file_write_tool(tool):
                tool_input = data.get("input", {})
                supervisor.observe_file_write(
                    tool, tool_input if isinstance(tool_input, dict) else {},
                )
