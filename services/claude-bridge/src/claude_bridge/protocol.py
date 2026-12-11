"""WebSocket message protocol for the Claude Code bridge.

Defines typed messages for client→server and server→client communication.
"""

from __future__ import annotations

import json
from typing import Any, Literal, NotRequired, TypedDict

# ---------------------------------------------------------------------------
# Client → Server messages
# ---------------------------------------------------------------------------


class AuthMessage(TypedDict):
    type: Literal["auth"]
    token: str
    project_id: str


class UserMessageMessage(TypedDict):
    """Required: type + content. Optional: conversation_id, attachments.

    ``conversation_id`` binds the turn to a persistent AI-chat conversation
    (migration 025). The bridge persists the turn and replays the stored
    transcript for context — it no longer relies on a Claude ``--resume``
    session, so ``session_id`` is accepted but ignored on this path.
    """

    type: Literal["user_message"]
    content: str
    conversation_id: NotRequired[str | None]
    # Fresh access token for server-side persistence. The token captured at
    # WS-connect expires mid-session (~10 min TTL); the UI sends the current
    # one per turn so the bridge's api-gateway calls don't silently 401.
    token: NotRequired[str | None]
    session_id: NotRequired[str | None]
    attachments: NotRequired[list[dict] | None]
    # ``attachments`` shape: [{"data": "base64...", "mime_type": "image/png", "name": "screenshot.png"}, ...]
    # Never read from a client: the bridge sets it on a message it queued, so the turn that finally
    # runs it writes its rows under the id the person's echo already carries.
    prompt_request_id: NotRequired[str]


class ClearSessionMessage(TypedDict):
    type: Literal["clear_session"]


class CancelMessage(TypedDict):
    """Stop the running turn of ``conversation_id``. A socket carries the turns of several
    conversations; without the id, the only turn the socket runs is meant."""

    type: Literal["cancel"]
    conversation_id: NotRequired[str]


class ResumeStreamMessage(TypedDict):
    """Re-attach a (re)connected socket to a conversation's in-flight turn.

    Sent right after ``session_init`` when the UI may have left a turn mid-
    stream (navigated away / reloaded / network blip). The bridge replays the
    turn's buffered events to this socket and streams its continuation live, so
    the answer resumes instead of only reappearing on a manual reload. A no-op
    when no turn is in flight for the conversation (the hub hands a one-shot EOF).
    """

    type: Literal["resume_stream"]
    conversation_id: str


class AnswerPermissionMessage(TypedDict):
    """T6.7 — workspace permission flow.

    Sent from UI to bridge when the user resolves a `permission_request`.
    The `request_id` MUST match the corresponding PermissionRequestResponse.
    """

    type: Literal["answer_permission"]
    request_id: str
    decision: str  # "allow" | "deny"


class AnswerQuestionMessage(TypedDict):
    """T6.7 — workspace question flow.

    Sent from UI to bridge when the user types a reply to a
    `question_raised`. Empty `answer` is a valid response (means "no
    additional context") and is NOT rejected by the parser.
    """

    type: Literal["answer_question"]
    question_id: str
    answer: str
    # Fresh access token for server-side persistence. A question turn parks while
    # the human decides, so the token captured at turn-start can EXPIRE before
    # the post-answer assistant turn is persisted (401 → lost answer). The UI
    # refreshes the token and resends it here so the bridge persists with a live
    # one — the same refresh contract as ``user_message``.
    token: NotRequired[str | None]


ClientMessage = (
    AuthMessage
    | UserMessageMessage
    | ClearSessionMessage
    | CancelMessage
    | ResumeStreamMessage
    | AnswerPermissionMessage
    | AnswerQuestionMessage
)


_PERMISSION_DECISIONS: frozenset[str] = frozenset({"allow", "deny"})


def parse_client_message(raw: str) -> ClientMessage:
    """Parse a raw JSON string into a typed client message."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = f"Invalid JSON: {exc}"
        raise ValueError(msg) from exc

    if not isinstance(data, dict) or "type" not in data:
        msg = "Missing 'type' field in message"
        raise ValueError(msg)

    msg_type = data["type"]

    if msg_type == "auth":
        return AuthMessage(type="auth", token=data["token"], project_id=data["project_id"])

    if msg_type == "user_message":
        result = UserMessageMessage(type="user_message", content=data["content"])
        if "conversation_id" in data and data["conversation_id"] is not None:
            result["conversation_id"] = data["conversation_id"]
        if "token" in data and data["token"]:
            result["token"] = data["token"]
        if "session_id" in data and data["session_id"] is not None:
            result["session_id"] = data["session_id"]
        if "attachments" in data and isinstance(data["attachments"], list) and data["attachments"]:
            result["attachments"] = data["attachments"]
        return result

    if msg_type == "clear_session":
        return ClearSessionMessage(type="clear_session")

    if msg_type == "cancel":
        cancel = CancelMessage(type="cancel")
        if isinstance(data.get("conversation_id"), str) and data["conversation_id"]:
            cancel["conversation_id"] = data["conversation_id"]
        return cancel

    if msg_type == "resume_stream":
        if "conversation_id" not in data or not isinstance(data["conversation_id"], str):
            err = "resume_stream: missing or invalid conversation_id"
            raise ValueError(err)
        return ResumeStreamMessage(
            type="resume_stream", conversation_id=data["conversation_id"],
        )

    if msg_type == "answer_permission":
        return _parse_answer_permission(data)

    if msg_type == "answer_question":
        return _parse_answer_question(data)

    msg = f"Unknown message type: {msg_type}"
    raise ValueError(msg)


def _parse_answer_permission(data: dict[str, Any]) -> AnswerPermissionMessage:
    if "request_id" not in data or not isinstance(data["request_id"], str):
        err = "answer_permission: missing or invalid request_id"
        raise ValueError(err)
    if "decision" not in data or not isinstance(data["decision"], str):
        err = "answer_permission: missing or invalid decision"
        raise ValueError(err)
    if data["decision"] not in _PERMISSION_DECISIONS:
        allowed = sorted(_PERMISSION_DECISIONS)
        err = (
            f"answer_permission: decision must be one of {allowed}, "
            f"got {data['decision']!r}"
        )
        raise ValueError(err)
    return AnswerPermissionMessage(
        type="answer_permission",
        request_id=data["request_id"],
        decision=data["decision"],
    )


def _parse_answer_question(data: dict[str, Any]) -> AnswerQuestionMessage:
    if "question_id" not in data or not isinstance(data["question_id"], str):
        err = "answer_question: missing or invalid question_id"
        raise ValueError(err)
    if "answer" not in data or not isinstance(data["answer"], str):
        err = "answer_question: missing or invalid answer (must be string, may be empty)"
        raise ValueError(err)
    answer_msg = AnswerQuestionMessage(
        type="answer_question",
        question_id=data["question_id"],
        answer=data["answer"],
    )
    if "token" in data and data["token"]:
        answer_msg["token"] = data["token"]
    return answer_msg


# ---------------------------------------------------------------------------
# Server → Client messages
# ---------------------------------------------------------------------------


class SessionInitResponse(TypedDict):
    type: Literal["session_init"]
    project_name: str


class PromptRequestIdResponse(TypedDict):
    """Tells the client which prompt_request_id the in-flight turn carries, so a
    later reconnect can correlate the resumed stream. Sent at turn start; mirrors
    the workspace ``prompt_request_id`` frame."""

    type: Literal["prompt_request_id"]
    prompt_request_id: str
    # True when the message was taken while another turn of the conversation was running: it waits
    # for that turn (or is said into it) instead of starting one now. Absent at a turn's own start.
    queued: NotRequired[bool]


class SessionStartedResponse(TypedDict):
    type: Literal["session_started"]
    session_id: str
    model: str


class TextDeltaResponse(TypedDict):
    type: Literal["text_delta"]
    text: str


class ToolStartResponse(TypedDict):
    type: Literal["tool_start"]
    tool_use_id: str
    tool: str
    input: dict[str, Any]


class ToolResultImage(TypedDict):
    """One image returned inside a ``tool_result`` (clean base64).

    Carried from the runner's stream parser to the bridge, which materialises
    each image as an inline conversation artifact and then STRIPS this heavy
    field before the ``tool_result`` is streamed to the UI or persisted — raw
    image bytes never ride the WS frame nor land in the jsonb payload (the
    bytes-in-jsonb crash this whole path replaces).
    """

    media_type: str
    data_b64: str


class ToolResultResponse(TypedDict):
    type: Literal["tool_result"]
    tool_use_id: str
    content: str
    is_error: bool
    # Present only between parse and the bridge's materialise-to-artifact step;
    # absent on the wire and in storage. See ToolResultImage.
    images: NotRequired[list[ToolResultImage]]


class ModelTokens(TypedDict):
    """One model's tokens in one turn, by kind, as the vendor reported them (``token_extractors``).

    ``input_tokens`` is the NON-cached prompt, ``cache_read_tokens`` the cached one;
    ``cache_creation_tokens`` every cache write, split into ``_five_minute`` / ``_one_hour`` where the vendor
    reports the split; ``output_tokens`` the completion with the thinking inside it, ``thinking_tokens`` that part
    apart.
    """

    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cache_creation_five_minute_tokens: int
    cache_creation_one_hour_tokens: int
    thinking_tokens: int


class TokenUsage(TypedDict):
    """What one turn spent: every agent, per model. ``reported`` is False when the runner gave no counts —
    the spend is unknown, not zero. No price (owner decision 2026-10-28)."""

    models: list[ModelTokens]
    reported: bool


class TurnCompleteResponse(TypedDict):
    type: Literal["turn_complete"]
    session_id: str
    duration_ms: int
    # The tokens this turn spent (``token_extractors``); ``reported=False`` when the runner gave none.
    usage: TokenUsage


class ErrorResponse(TypedDict):
    type: Literal["error"]
    message: str
    code: str
    # The tokens a turn spent before it failed, when the vendor reported them (a Claude ``result`` with
    # ``is_error``). Absent for errors that are not the end of a model turn.
    usage: NotRequired[TokenUsage]


class WarningResponse(TypedDict):
    """Non-fatal notice surfaced to UI (e.g. truncated output, failed hook).

    Unlike ErrorResponse, does NOT reset the session — the conversation can continue.
    """

    type: Literal["warning"]
    message: str
    code: str  # "max_tokens_truncated", "hook_failed", etc.


class CancelAckResponse(TypedDict):
    """The verdict on a ``cancel`` frame — what the stop actually ACHIEVED.

    The client sends ``cancel`` and previously got nothing back, so it had to
    assume the turn had stopped and reset its streaming state at once. That
    assumption is wrong precisely when it matters: the interrupt is written to
    the CLI's stdin, and a CLI executing a tool is not reading its stdin, so the
    request can sit unread while the turn keeps running and the screen says
    "stopped".

    ``outcome`` mirrors ``runner_protocol.CancelOutcome``:

    * ``stopped`` / ``nothing_to_stop`` — proven; the client may clear its
      streaming state.
    * ``unconfirmed`` — the turn MAY still be running. The client must keep
      showing work in progress and must NOT drop the frames still arriving.
    """

    type: Literal["cancel_ack"]
    outcome: Literal["stopped", "unconfirmed", "nothing_to_stop"]
    message: str


class PermissionRequestResponse(TypedDict):
    """T6.7 — workspace permission flow request.

    Emitted when the assistant needs user approval before performing a
    side-effecting action (file write, shell exec, etc.). UI surfaces an
    inline approval card (low-stakes) or a modal (`destructive=True`)
    and replies with `answer_permission` carrying the same `request_id`.
    """

    type: Literal["permission_request"]
    request_id: str
    prompt: str
    destructive: bool


class QuestionRaisedResponse(TypedDict):
    """T6.7 — workspace question flow.

    Emitted when the assistant pauses to ask the user for clarification
    or context. UI surfaces an inline reply input and answers with
    `answer_question` carrying the same `question_id`.
    """

    type: Literal["question_raised"]
    question_id: str
    question: str


class QuestionOutcomeResponse(TypedDict):
    """The verdict on a human's answer to an earlier `question_raised`.

    A card that collapses to "done" the moment the answer reaches the server
    is reporting delivery, not success. This event is the runner saying what
    the answer actually achieved, so the UI can show "checking…", a green
    confirmation, or the reason it was refused — and reopen for a correction.

    `status`: "checking" | "accepted" | "rejected" | "expired".
    """

    type: Literal["question_outcome"]
    question_id: str
    status: str
    message: str


class ThinkingDeltaResponse(TypedDict):
    """T6.7 — workspace thinking-stream event.

    Streamed in chunks while the assistant is in extended-thinking mode.
    UI groups consecutive thinking_delta events into a collapsible
    accordion (T6.3 ChatStream / ThinkingAccordion).
    """

    type: Literal["thinking_delta"]
    text: str


class NarrationResponse(TypedDict):
    """What the model said to the person between tool calls, delivered as a ``thinking`` block.

    With thinking on, the CLI asks the API for ``thinking.display: "updates"`` and the server
    returns that prose as a ``thinking`` block; the CLI names such blocks in the frame's
    ``narration_block_indexes``. It is addressed to the person (often the answer to a message
    said into the turn), so it is shown — as a note beside the work, never as the answer.

    Arrives whole, once its block has ended: while a ``thinking`` block streams nothing yet says
    whether it is narration or reasoning.
    """

    type: Literal["narration"]
    text: str


class CommandLifecycleResponse(TypedDict):
    """The CLI's own report on a message written to it with our id (``uuid``) mid-turn.

    ``command_uuid`` is the message's ``prompt_request_id``; ``state`` is the CLI's word —
    ``queued`` (it holds the message), ``started`` (the model is reading it now), ``completed``.
    ``started`` is the moment the person's message enters the conversation.
    """

    type: Literal["command_lifecycle"]
    command_uuid: str
    state: str


class RateLimitStatusResponse(TypedDict):
    """Rate-limit telemetry from claude CLI.

    Emitted at the start of each turn; UI surfaces it as a banner so the user
    can see when the limit resets and whether overage is available.
    """

    type: Literal["rate_limit_status"]
    status: str  # "allowed" | "warning" | "exceeded" (claude's vocabulary)
    rate_limit_type: str  # "five_hour" | "weekly" | ...
    resets_at: int  # unix timestamp, 0 if not supplied
    is_using_overage: bool
    overage_disabled_reason: str  # "" when not disabled


ServerMessage = (
    SessionInitResponse
    | PromptRequestIdResponse
    | SessionStartedResponse
    | TextDeltaResponse
    | ToolStartResponse
    | ToolResultResponse
    | TurnCompleteResponse
    | ErrorResponse
    | WarningResponse
    | CancelAckResponse
    | RateLimitStatusResponse
    | PermissionRequestResponse
    | QuestionRaisedResponse
    | QuestionOutcomeResponse
    | ThinkingDeltaResponse
    | NarrationResponse
    | CommandLifecycleResponse
)


def serialize_server_message(msg: ServerMessage) -> str:
    """Serialize a server message to JSON string."""
    return json.dumps(dict(msg), ensure_ascii=False)
