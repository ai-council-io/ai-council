"""Workspace chat WebSocket (P6.5, T6.10.f, ADR-025).

Bridges the workspace UI to the council-agent-side runner via a
single long-lived WebSocket per open task.  Authoritative description
of the architecture and the four chat ops lives in
``knowledge/note/22e46db9d2f748d8b6475262d79d8eba``, the section on phase P6.5.

Wire shape (mirrors legacy ``/ws/claude`` so the UI's existing
``use-claude-ws.ts`` patterns transfer 1:1):

Client → server JSON envelopes:
    {"type": "user_message", "content": str, "attachments": [str, ...]}
    {"type": "cancel"}
    {"type": "answer_permission", "request_id": str, "decision": "allow"|"deny"}
    {"type": "answer_question", "question_id": str, "answer": str}

Server → client JSON envelopes:
    First frame after socket-accept:
        {"type": "auth_ok"} or socket close with 4401
    On each user_message:
        {"type": "prompt_request_id", "prompt_request_id": str}
        ... a stream of typed PromptEvent variants ...
        {"type": "turn_complete", ...} or {"type": "error", ...}
    On any orchestrator/agent failure:
        {"type": "error", "message": str, "code": str}

Authentication
--------------

WebSocket clients can't set arbitrary headers in the browser API, so
authentication piggy-backs on the standard query-param convention used
by the legacy ``/ws/claude`` endpoint:

    wss://host/api/v1/ws/tasks/{task_id}?token=<jwt>

The JWT is validated inline against the same secret + algorithm the
HTTP middleware uses.  ``vm_agent`` tokens are rejected — only browser
sessions can drive workspace chat.

Ownership
---------

Before accepting the socket, the handler resolves the task row from
state-service and verifies its ``user_id`` matches the JWT's ``sub``.
A mismatch closes the socket with 4403; a missing row closes with 4404.

Concurrency
-----------

Per task, only one prompt is in flight at a time (first iteration
contract — see workflow's ``submit_user_prompt`` signal handler).
Concurrent prompts from the same WS are dropped at the workflow layer
with a logged warning.  ``cancel`` + ``answer_*`` ops can interleave
freely: each becomes its own ``DispatchToAgent`` call, runs on the
agent's runner_registry, and never blocks the long-running RunPrompt.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from typing import Any

import jwt
from ai_council_proto.ai_council.agent_gateway.v1 import (
    StreamPromptEventsRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AnswerPermissionRequest as OrcAnswerPermissionRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    AnswerQuestionRequest as OrcAnswerQuestionRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    CancelTurnRequest as OrcCancelTurnRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    DeliveryOutcome as OrcDeliveryOutcome,
)
from ai_council_proto.ai_council.state.v1 import (
    AppendChatMessageRequest,
    GetTaskRequest,
    GetTurnChatRowsRequest,
    SetTaskSessionIdRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ChatMessage as ProtoChatMessage,
)
from ai_council_proto.ai_council.task_workspace.v1 import (
    WatchTaskDiffRequest,
)
from ai_council_shared.prompt_events import prompt_event_payload
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.config import settings
from api_gateway.extension import SocketRefused, installed_extension
from api_gateway.task_submit import BudgetExceededError, submit_task_prompt

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/v1/ws", tags=["workspace-chat"])


# WS close codes — IANA-reserved 4xxx range.  Pick distinct codes per
# failure class so the UI can branch (4401 → "log in again", 4403 →
# "this task isn't yours", 4404 → "task gone", 4500 → "transport").
_WS_CLOSE_AUTH = 4401
_WS_CLOSE_FORBIDDEN = 4403
_WS_CLOSE_NOT_FOUND = 4404
_WS_CLOSE_INTERNAL = 4500
_WS_CLOSE_INVALID = 4400


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------


class _WSAuthError(Exception):
    """Raised by :func:`_authenticate_ws` to short-circuit handler setup."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _authenticate_ws(websocket: WebSocket) -> str:
    """Validate the JWT on a fresh WS handshake; return ``user_id``.

    Browsers can't set headers on ``new WebSocket(url)`` so the token
    rides as ``?token=<jwt>``.  Same secret + algorithm as the HTTP
    middleware (``api_gateway.middleware.auth``).
    """
    token = websocket.query_params.get("token", "")
    if not token:
        raise _WSAuthError(_WS_CLOSE_AUTH, "missing token")

    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.ExpiredSignatureError as exc:
        raise _WSAuthError(_WS_CLOSE_AUTH, "token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise _WSAuthError(_WS_CLOSE_AUTH, f"invalid token: {exc}") from exc

    jwt_type = payload.get("type", "session")
    if jwt_type != "session":
        # vm_agent tokens are for council-agent → agent-gateway, never
        # for workspace UI → api-gateway.  Reject explicitly.
        raise _WSAuthError(_WS_CLOSE_FORBIDDEN, f"unsupported jwt type: {jwt_type}")

    user_id = payload.get("sub")
    if not user_id:
        raise _WSAuthError(_WS_CLOSE_AUTH, "token missing sub claim")
    return user_id


async def _admit_socket(websocket: WebSocket) -> None:
    """Let the gateway extension refuse the socket (ADR-230): HTTP middleware never sees one."""
    try:
        await installed_extension(websocket).admit_socket()
    except SocketRefused as refused:
        raise _WSAuthError(refused.code, refused.reason) from refused


# ---------------------------------------------------------------------------
# Task ownership + vm_id resolution
# ---------------------------------------------------------------------------


async def _resolve_task_ownership(
    grpc_pool: Any,  # noqa: ANN401 — runtime dep, see GRPCClientPool
    task_id: str,
    user_id: str,
) -> str:
    """Return the task's ``vm_id``; raise on auth failures.

    state-service ``GetTask`` is the authoritative ownership oracle —
    using it here keeps the gate aligned with the rest-of-the-tasks-API
    convention.  Empty ``vm_id`` is a developer bug (every workspace
    task has one), but we surface it as 4404 rather than 4500 because
    "no VM" means there's nothing to chat with regardless.
    """
    try:
        resp = await grpc_pool.state.get_task(GetTaskRequest(task_id=task_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise _WSAuthError(_WS_CLOSE_NOT_FOUND, "task not found") from exc
        raise _WSAuthError(_WS_CLOSE_INTERNAL, f"state error: {exc.message}") from exc

    task = resp.task
    if task.user_id != user_id:
        # Ownership mismatch — never disclose existence vs. ownership;
        # both surface as 4403 to prevent enumeration.
        raise _WSAuthError(_WS_CLOSE_FORBIDDEN, "task not accessible")
    if not task.vm_id:
        raise _WSAuthError(_WS_CLOSE_NOT_FOUND, "task has no associated VM")

    return task.vm_id


# ---------------------------------------------------------------------------
# PromptEvent → UI JSON serializer
# ---------------------------------------------------------------------------


def _current_oneof(msg: object, group: str) -> str | None:
    """Return the name of the active oneof branch on ``msg`` for ``group``.

    betterproto raises ``AttributeError`` when you access a non-active
    oneof field, so direct ``if msg.foo is not None`` doesn't work.
    Mirror the helper used by council-agent + agent-gateway: read
    ``_group_current`` off the betterproto instance.
    """
    groups = getattr(msg, "_group_current", None)
    if isinstance(groups, dict):
        return groups.get(group)
    return None


def _prompt_event_to_ui_json(event: Any) -> dict[str, Any] | None:  # noqa: ANN401
    """Translate a ``PromptEvent`` proto to the wire JSON the UI expects.

    Mirrors the legacy ``/ws/claude`` shape: 11 type variants flat at
    the JSON top-level (no oneof envelope).  ``ToolStartEvent.input_json``
    is parsed back into a dict so the UI sees structured input rather
    than a pre-stringified blob (council-agent serialises it for proto
    transport; UI should not have to re-parse).

    Returns ``None`` for unknown / unset variants.
    """
    base = {"prompt_request_id": event.request_id}

    # Determine the active oneof branch FIRST — accessing a non-active
    # branch on a betterproto message raises ``AttributeError`` (NOT
    # returns None).  See ``_current_oneof`` above.
    branch = _current_oneof(event, "payload")
    if branch is None:
        logger.warning(
            "PromptEvent has no active oneof; dropping (request_id=%s)",
            event.request_id,
        )
        return None

    if branch == "session_started":
        return {
            **base,
            "type": "session_started",
            "session_id": event.session_started.session_id,
            "model": event.session_started.model,
        }

    if branch == "text_delta":
        return {**base, "type": "text_delta", "text": event.text_delta.text}

    if branch == "thinking_delta":
        return {
            **base,
            "type": "thinking_delta",
            "text": event.thinking_delta.text,
        }

    if branch == "tool_start":
        try:
            tool_input = json.loads(event.tool_start.input_json or "{}")
        except (json.JSONDecodeError, TypeError):
            # Defensive — agent SHOULD always emit valid JSON; tolerate
            # corrupt frames as opaque strings rather than dropping the
            # UI's tool pill entirely.
            tool_input = {"_raw": event.tool_start.input_json}
        return {
            **base,
            "type": "tool_start",
            "tool_use_id": event.tool_start.tool_use_id,
            "tool": event.tool_start.tool,
            "input": tool_input,
        }

    if branch == "tool_result":
        return {
            **base,
            "type": "tool_result",
            "tool_use_id": event.tool_result.tool_use_id,
            "content": event.tool_result.content,
            "is_error": event.tool_result.is_error,
        }

    if branch in ("turn_complete", "error"):
        # The persisted row's own projection, tokens included: the live frame and the history a reload
        # hydrates carry one shape (``ai_council_shared.prompt_events``).
        return {**base, "type": branch, **prompt_event_payload(event, branch)}

    if branch == "warning":
        return {
            **base,
            "type": "warning",
            "message": event.warning.message,
            "code": event.warning.code,
        }

    if branch == "rate_limit_status":
        rls = event.rate_limit_status
        return {
            **base,
            "type": "rate_limit_status",
            "status": rls.status,
            "rate_limit_type": rls.rate_limit_type,
            "resets_at": rls.resets_at,
            "is_using_overage": rls.is_using_overage,
            "overage_disabled_reason": rls.overage_disabled_reason,
        }

    if branch == "permission_request":
        return {
            **base,
            "type": "permission_request",
            "request_id": event.permission_request.request_id,
            "prompt": event.permission_request.prompt,
            "destructive": event.permission_request.destructive,
        }

    if branch == "question_raised":
        return {
            **base,
            "type": "question_raised",
            "question_id": event.question_raised.question_id,
            "question": event.question_raised.question,
        }

    if branch == "question_outcome":
        return {
            **base,
            "type": "question_outcome",
            "question_id": event.question_outcome.question_id,
            "status": event.question_outcome.status,
            "message": event.question_outcome.message,
        }

    if branch == "mentor_message":
        return {
            **base,
            "type": "mentor_message",
            "variant": event.mentor_message.variant,
            "content": event.mentor_message.content,
        }

    logger.warning(
        "PromptEvent oneof %r has no UI mapping; dropping (request_id=%s)",
        branch, event.request_id,
    )
    return None


# ---------------------------------------------------------------------------
# Client message dispatch
# ---------------------------------------------------------------------------


async def _send_error(
    websocket: WebSocket, message: str, code: str = "client_error",
) -> None:
    """Best-effort send of an error envelope; ignore disconnects."""
    with contextlib.suppress(Exception):
        await websocket.send_json({
            "type": "error", "message": message, "code": code,
        })


#: Bounded poll for a turn's persisted terminal after a terminal-less stream
#: EOF. Sized to cover the EOF-vs-write race (the workflow's dispatch failure
#: and its terminal write land within a second or two of the stream ending),
#: not to wait out a real turn — one that is genuinely in flight streams its
#: own terminal and never reaches this path.
_TERMINAL_LOOKUP_ATTEMPTS = 8
_TERMINAL_LOOKUP_INTERVAL_SECONDS = 1.0


async def _forward_persisted_terminal(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
    user_id: str,
    prompt_request_id: str,
) -> None:
    """Deliver a turn's terminal from HISTORY when the live stream had none.

    ``StreamPromptEvents`` ends with a bare EOF whenever agent-gateway has
    nothing to say about the turn — the agent never connected, the dispatch
    never reached it, the session died, or the turn had already finished before
    this socket attached. The UI's completion oracle is a terminal event, so a
    silent EOF leaves it showing "agent is thinking" forever even though the
    turn is definitively over and its terminal row is already durable.

    So: when the live stream produced no terminal, read the turn's terminal row
    and send the matching frame. ``error`` / ``turn_complete`` both settle the
    turn in the UI and trigger history re-hydration, so the persisted rows
    (including the error's own text) render. Nothing is invented — if history
    has no terminal either, the turn genuinely IS still in flight and we stay
    quiet.

    The lookup POLLS rather than reading once: the EOF and the terminal write
    are a race. When no agent is connected the stream EOFs in milliseconds while
    the workflow is still on its way to writing the row, so a single read
    reliably loses and the UI hangs anyway — the exact symptom this exists to
    remove. A few seconds of polling costs nothing on a dead turn and covers the
    write.

    It asks for the TURN, not for a window it then searches. Reading the last
    500 rows and looking for this turn inside them worked only while a task
    stayed short: a turn whose terminal sits further back than that is a turn
    this function would declare still in flight, and the UI would hang on
    exactly the case the function exists to end.
    """
    if not (task_id and user_id and prompt_request_id):
        return

    terminal = None
    for attempt in range(_TERMINAL_LOOKUP_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_TERMINAL_LOOKUP_INTERVAL_SECONDS)
        try:
            resp = await grpc_pool.state.get_turn_chat_rows(
                GetTurnChatRowsRequest(
                    task_id=task_id,
                    user_id=user_id,
                    prompt_request_id=prompt_request_id,
                ),
            )
            terminal = next(
                (
                    m for m in reversed(list(resp.messages))
                    if m.kind in ("turn_complete", "error")
                ),
                None,
            )
        except Exception:  # noqa: BLE001 — best-effort; never break the socket
            logger.warning(
                "terminal lookup failed (task=%s, prompt=%s)",
                task_id, prompt_request_id, exc_info=True,
            )
            return
        if terminal is not None:
            break

    if terminal is None:
        return

    payload: dict[str, Any] = {}
    if terminal.payload_json:
        with contextlib.suppress(json.JSONDecodeError):
            decoded = json.loads(terminal.payload_json)
            if isinstance(decoded, dict):
                payload = decoded

    frame: dict[str, Any] = {
        "prompt_request_id": prompt_request_id, "type": terminal.kind, "tokens": payload.get("tokens"),
    }
    if terminal.kind == "error":
        frame["message"] = terminal.content or "The turn ended without a result."
        frame["code"] = str(payload.get("code", "")) or "turn_ended"
    else:
        frame["session_id"] = str(payload.get("session_id", ""))
        frame["duration_ms"] = payload.get("duration_ms", 0)
    logger.info(
        "prompt stream ended with no terminal; replaying persisted %s "
        "(task=%s, prompt=%s)",
        terminal.kind, task_id, prompt_request_id,
    )
    with contextlib.suppress(Exception):
        await websocket.send_json(frame)


async def _persist_session_id(
    grpc_pool: Any,  # noqa: ANN401
    task_id: str,
    session_id: str,
) -> None:
    """Persist the runner-minted ``session_id`` to ``task.session_id``.

    Called best-effort from ``_stream_prompt_events_to_ws`` when a
    ``session_started`` PromptEvent arrives.  The next ``user_message``
    on this task will then resume from this session via the orchestrator
    servicer's task-row read.

    Failures are logged but do NOT propagate — the chat stream keeps
    flowing even if state-service flapped during the persist call.
    Worst case: next turn re-runs as a fresh session, costing one
    redundant turn but staying functional.
    """
    if not task_id or not session_id:
        return
    try:
        await grpc_pool.state.set_task_session_id(
            SetTaskSessionIdRequest(task_id=task_id, session_id=session_id),
        )
    except GRPCError as exc:
        logger.warning(
            "set_task_session_id failed (task=%s, session=%s): %s",
            task_id, session_id, exc.message or exc,
        )
        return
    except Exception:  # noqa: BLE001 — defensive; persistence is best-effort
        logger.exception(
            "set_task_session_id raised (task=%s, session=%s)",
            task_id, session_id,
        )
        return


async def _stream_prompt_events_to_ws(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    vm_id: str,
    task_id: str,
    prompt_request_id: str,
    *,
    user_id: str = "",
) -> None:
    """Forward a turn's ``StreamPromptEvents`` frames to the WebSocket — live
    display only.

    Chat-history PERSISTENCE is owned server-side by the agent-gateway, which
    sees every event of every turn the instant the agent emits it,
    independent of any UI socket (see ``agent_gateway.prompt_persistence``).
    Historically persistence lived here and died with the socket, so a turn's
    tool/read/edit events were lost whenever the tab closed / refreshed /
    idled mid-turn. This handler now only:

    * forwards each event to the WebSocket so the UI renders live;
    * on ``turn_complete``, persists the runner-minted ``session_id`` to
      ``task.session_id`` (best-effort) so the next turn resumes context.

    If the socket drops mid-turn, history is unaffected.

    Terminates cleanly on:
      * ``StreamPromptEvents`` clean EOF (turn complete or never started)
      * gRPC error (logged + ``error`` frame to UI)
      * WebSocket disconnect (CancelledError propagates, suppressed)

    A clean EOF that carried NO terminal is not "nothing happened" — it is the
    shape agent-gateway returns for a turn it knows nothing about (agent never
    connected, dispatch never landed, turn already finished before we attached).
    In that case the turn's terminal is replayed from history, so the UI settles
    instead of waiting on a reply that will never stream.
    """
    terminal_seen = False

    try:
        async for event in grpc_pool.agent_gateway.stream_prompt_events(
            StreamPromptEventsRequest(vm_id=vm_id, request_id=prompt_request_id),
        ):
            branch = _current_oneof(event, "payload")
            if branch in ("turn_complete", "error"):
                terminal_seen = True

            # Persist the runner-minted session_id ONLY on
            # ``turn_complete`` — i.e. after claude has actually flushed
            # its conversation file to disk.  Persisting on the earlier
            # ``session_started`` frame is tempting (one less branch,
            # data lands sooner) but it leaves a stale row when the
            # turn aborts mid-flight: the next turn dispatches with
            # ``--resume <id>``, claude reports "No conversation found"
            # and the user sees an opaque "Unknown error".  council-
            # agent's run_prompt handler auto-recovers from that case
            # (see _stderr_says_session_missing); this guard ensures
            # the auto-recovery never has to fire in the first place
            # for a clean turn.  Persistence remains best-effort so
            # state-service flap doesn't stall the stream.
            if branch == "turn_complete":
                tc = event.turn_complete
                if tc is not None and tc.session_id:
                    await _persist_session_id(grpc_pool, task_id, tc.session_id)

            ui_json = _prompt_event_to_ui_json(event)
            if ui_json is None:
                continue
            try:
                await websocket.send_json(ui_json)
            except Exception:  # noqa: BLE001 — disconnect / closed socket
                # Client gone; drop the rest silently.  The orchestrator
                # workflow keeps running independently — this only stops
                # forwarding events into a dead socket.
                return
    except GRPCError as exc:
        logger.warning(
            "StreamPromptEvents failed (vm_id=%s, prompt_request_id=%s): %s",
            vm_id, prompt_request_id, exc,
        )
        await _send_error(
            websocket,
            f"prompt stream error: {exc.message or 'unknown'}",
            "stream_error",
        )
        return
    except asyncio.CancelledError:
        # WebSocket teardown cancels us — clean exit.
        raise
    except Exception:  # noqa: BLE001 — defensive wrapper
        logger.exception(
            "Unexpected error in StreamPromptEvents bridge (vm_id=%s, "
            "prompt_request_id=%s)",
            vm_id, prompt_request_id,
        )
        await _send_error(websocket, "internal stream error", "internal")
        return

    if not terminal_seen:
        await _forward_persisted_terminal(
            grpc_pool, websocket, task_id, user_id, prompt_request_id,
        )


async def _persist_chat_event(
    *,
    grpc_pool: Any,  # noqa: ANN401
    task_id: str,
    user_id: str,
    prompt_request_id: str,
    role: str,
    kind: str,
    content: str = "",
    payload_json: str = "",
    attachments_json: str = "",
    turn_seq: int = 0,
) -> None:
    """Append one chat row via the unary RPC, swallowing any failure.

    Used for events that arrive outside the agent-stream lifetime —
    user prompts (POST + WS inbound) and permission/question
    resolutions. State-service resolves ``project_id`` from the task
    row; the gateway never has to forward it.
    """
    msg = ProtoChatMessage(
        task_id=task_id,
        user_id=user_id,
        prompt_request_id=prompt_request_id,
        role=role,
        kind=kind,
        content=content,
        payload_json=payload_json,
        attachments_json=attachments_json,
        turn_seq=turn_seq,
    )
    try:
        await grpc_pool.state.append_chat_message(
            AppendChatMessageRequest(message=msg),
        )
    except Exception:
        logger.warning(
            "chat persist: append_chat_message failed (task=%s, kind=%s)",
            task_id, kind, exc_info=True,
        )


def _ensure_prompt_subscription(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    vm_id: str,
    task_id: str,
    prompt_request_id: str,
    bg_tasks: set[asyncio.Task[None]],
    subscribed: set[str],
    *,
    user_id: str = "",
) -> None:
    """Spawn a ``StreamPromptEvents``→WS subscriber for ``prompt_request_id``
    unless one is already running on this socket. Idempotent per (socket, prid).

    The agent-gateway prompt-event queue is a LIVE pub/sub with NO replay — events
    are silently dropped when no subscriber is attached (``push_prompt_event``).
    Historically the subscriber was spawned ONLY when a ``user_message`` was
    submitted on THIS socket, so a browser that reconnects mid-turn (reload,
    network blip) or lands on a turn parked at a question gets NO live events:
    everything only reappears on a manual page reload (history re-hydration). This
    lets the connect/``resume_stream`` path (re)attach a subscriber to an in-flight
    turn so its continuation streams live.
    """
    if not prompt_request_id or prompt_request_id in subscribed:
        return
    subscribed.add(prompt_request_id)
    task = asyncio.create_task(
        _stream_prompt_events_to_ws(
            grpc_pool, websocket, vm_id, task_id, prompt_request_id,
            user_id=user_id,
        ),
    )
    bg_tasks.add(task)
    task.add_done_callback(bg_tasks.discard)


async def _handle_resume_stream(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
    vm_id: str,
    user_id: str,
    payload: dict[str, Any],
    bg_tasks: set[asyncio.Task[None]],
    subscribed: set[str],
) -> None:
    """Re-attach a live subscriber to an in-flight turn after the browser
    (re)connected.

    The UI sends ``{"type": "resume_stream", "prompt_request_id": ...}`` right
    after auth when its hydrated history shows a turn with no terminal event
    (parked on a question, or still streaming) — so the turn's continuation
    streams live instead of only surfacing on a manual reload. A no-op when the
    turn already completed (agent-gateway hands a late subscriber a one-shot EOF)
    or when this socket is already subscribed to that prid.
    """
    prompt_request_id = payload.get("prompt_request_id", "") or ""
    if not isinstance(prompt_request_id, str) or not prompt_request_id:
        await _send_error(
            websocket, "resume_stream requires prompt_request_id", "invalid_envelope",
        )
        return
    _ensure_prompt_subscription(
        grpc_pool, websocket, vm_id, task_id, prompt_request_id,
        bg_tasks, subscribed, user_id=user_id,
    )


async def _handle_user_message(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
    vm_id: str,
    user_id: str,
    payload: dict[str, Any],
    bg_tasks: set[asyncio.Task[None]],
    subscribed: set[str],
) -> None:
    """Submit a fresh prompt + spawn the StreamPromptEvents subscriber."""
    content = payload.get("content", "")
    attachments = payload.get("attachments", []) or []
    if not isinstance(content, str) or not content.strip():
        await _send_error(websocket, "user_message.content is required")
        return
    if not isinstance(attachments, list) or not all(
        isinstance(p, str) for p in attachments
    ):
        await _send_error(
            websocket, "user_message.attachments must be a list of strings",
        )
        return

    # Token-cap gate + dispatch, shared with the REST fallback route so a socket
    # the browser could not use never becomes a way around the caps
    # (``api_gateway.task_submit``). It is the only enforcement point, for
    # every runner: nothing stops a turn midway.
    try:
        prompt_request_id = await submit_task_prompt(
            grpc_pool, task_id, content, attachments,
        )
    except BudgetExceededError as exc:
        with contextlib.suppress(Exception):
            await websocket.send_json({
                "type": "budget_exceeded",
                "message": str(exc),
                "reached": [
                    {"kind": r.kind, "cap": r.cap, "spent": r.spent} for r in exc.reached
                ],
                "turns_without_tokens": exc.turns_without_tokens,
            })
        return
    except GRPCError as exc:
        await _send_error(
            websocket,
            f"submit failed: {exc.message or 'unknown'}",
            "submit_error",
        )
        return
    except Exception:  # noqa: BLE001 — defensive
        logger.exception("submit_user_prompt failed for task=%s", task_id)
        await _send_error(websocket, "internal submit error", "internal")
        return

    # No chat persist here: the ``user_message`` row is owned by the
    # orchestrator's ``submit_user_prompt`` — the single choke point every
    # submit path funnels through. A gateway-side write would be the second
    # owner of the row, and the owner that orchestrator-only paths bypass
    # (transcript without its question, observed live 2026-08-06). The user
    # still sees their text immediately via the optimistic UI echo.

    # Tell the UI which prompt_request_id to bind subsequent events
    # against.  Sent BEFORE the StreamPromptEvents subscription is
    # ready — race-tolerant because PromptEvent frames carry their own
    # ``prompt_request_id`` field for correlation.
    with contextlib.suppress(Exception):
        await websocket.send_json({
            "type": "prompt_request_id",
            "prompt_request_id": prompt_request_id,
        })

    # Spawn the streaming subscriber.  Tracked in ``bg_tasks`` (WS-close cleanup
    # cancels it) and in ``subscribed`` so a later resume_stream for the same turn
    # is a no-op rather than a duplicate drain.
    _ensure_prompt_subscription(
        grpc_pool, websocket, vm_id, task_id, prompt_request_id,
        bg_tasks, subscribed, user_id=user_id,
    )


async def _handle_cancel(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
    payload: dict[str, Any],
) -> None:
    """Forward a cancel signal to the orchestrator.

    The cancel applies to whichever turn is currently in flight on the
    workflow — first iteration serializes turns, so there's at most one.
    UI may pass ``prompt_request_id`` explicitly if it wants to cancel
    a specific turn (helpful when a stale cancel arrives after a new
    turn has already started); empty falls through to "the active one
    on the workflow side", which the workflow's signal handler then
    treats as a no-op if no match.
    """
    prompt_request_id = payload.get("prompt_request_id", "") or ""
    if not isinstance(prompt_request_id, str):
        await _send_error(websocket, "cancel.prompt_request_id must be a string")
        return
    if not prompt_request_id:
        await _send_error(
            websocket, "cancel requires prompt_request_id of the active turn",
        )
        return

    try:
        resp = await grpc_pool.orchestrator.cancel_turn(
            OrcCancelTurnRequest(
                task_id=task_id, prompt_request_id=prompt_request_id,
            ),
        )
    except GRPCError as exc:
        await _send_error(
            websocket, f"cancel failed: {exc.message}", "cancel_error",
        )
        return
    except Exception:  # noqa: BLE001
        logger.exception("cancel_turn failed for task=%s", task_id)
        await _send_error(websocket, "internal cancel error", "internal")
        return

    # A cancel that reached nobody is not an error the user caused, but leaving
    # the stop button looking like it worked while the worker keeps running is
    # worse than a line of text saying otherwise.
    reason = _undelivered_reason(resp.outcome, resp.detail)
    if reason is not None:
        await _send_error(websocket, reason, "cancel_error")


#: Outcomes on which a control frame did NOT reach a runner. The socket must
#: say so and must NOT write the resolution row: a persisted "permission
#: resolved" that nobody applied reads, on reload, exactly like one that was.
_UNDELIVERED_MESSAGE = {
    OrcDeliveryOutcome.NO_LISTENER: (
        "Nothing was waiting for this any more — the turn had already ended."
    ),
    OrcDeliveryOutcome.TASK_GONE: (
        "This task is no longer running turns."
    ),
    OrcDeliveryOutcome.UNREACHABLE: (
        "Council could not reach the workspace agent, so it cannot tell "
        "whether this arrived. Nothing was recorded — try again in a moment."
    ),
}


def _undelivered_reason(outcome: Any, detail: str) -> str | None:  # noqa: ANN401
    """The sentence to send back, or ``None`` when the runner took the frame.

    Reading the orchestrator's verdict is the point: this socket used to
    discard it and write the resolution row unconditionally, so a decision the
    runner never saw looked, in history and on reload, exactly like one it did
    (the same silence that cost task 836b87d2 two days).
    """
    # ``==`` and not ``is``: betterproto coerces an enum field to a plain int
    # on construction, restoring the enum only on wire decode.
    if outcome == OrcDeliveryOutcome.DELIVERED:
        return None
    base = _UNDELIVERED_MESSAGE.get(
        outcome, "Council could not deliver this to the workspace agent.",
    )
    return f"{base} ({detail})" if detail else base


async def _handle_answer_permission(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> None:
    prompt_request_id = payload.get("prompt_request_id", "") or ""
    request_id = payload.get("request_id", "") or ""
    decision = payload.get("decision", "") or ""
    if not (
        isinstance(prompt_request_id, str)
        and isinstance(request_id, str)
        and isinstance(decision, str)
    ):
        await _send_error(websocket, "answer_permission fields must be strings")
        return
    if decision not in ("allow", "deny"):
        await _send_error(
            websocket, "answer_permission.decision must be 'allow' or 'deny'",
        )
        return

    try:
        resp = await grpc_pool.orchestrator.answer_permission(
            OrcAnswerPermissionRequest(
                task_id=task_id,
                prompt_request_id=prompt_request_id,
                request_id=request_id,
                decision=decision,
            ),
        )
    except GRPCError as exc:
        await _send_error(
            websocket,
            f"answer_permission failed: {exc.message}",
            "answer_error",
        )
        return
    except Exception:  # noqa: BLE001
        logger.exception("answer_permission failed for task=%s", task_id)
        await _send_error(websocket, "internal answer error", "internal")
        return

    reason = _undelivered_reason(resp.outcome, resp.detail)
    if reason is not None:
        await _send_error(websocket, reason, "answer_error")
        return

    await _persist_chat_event(
        grpc_pool=grpc_pool,
        task_id=task_id,
        user_id=user_id,
        prompt_request_id=prompt_request_id,
        role="user",
        kind="permission_resolved",
        payload_json=json.dumps(
            {"request_id": request_id, "decision": decision},
        ),
        # turn_seq=-1 → server picks MAX(turn_seq for prompt_request_id) + 1
        # so resolutions slot at the end of the current turn.
        turn_seq=-1,
    )


async def _handle_answer_question(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> None:
    prompt_request_id = payload.get("prompt_request_id", "") or ""
    question_id = payload.get("question_id", "") or ""
    answer = payload.get("answer", "")  # empty allowed per protocol
    if not (
        isinstance(prompt_request_id, str)
        and isinstance(question_id, str)
        and isinstance(answer, str)
    ):
        await _send_error(websocket, "answer_question fields must be strings")
        return

    try:
        resp = await grpc_pool.orchestrator.answer_question(
            OrcAnswerQuestionRequest(
                task_id=task_id,
                prompt_request_id=prompt_request_id,
                question_id=question_id,
                answer=answer,
            ),
        )
    except GRPCError as exc:
        await _send_error(
            websocket,
            f"answer_question failed: {exc.message}",
            "answer_error",
        )
        return
    except Exception:  # noqa: BLE001
        logger.exception("answer_question failed for task=%s", task_id)
        await _send_error(websocket, "internal answer error", "internal")
        return

    # No resume-as-a-new-turn here, unlike the REST road: this frame carries a
    # caller-supplied ``prompt_request_id`` rather than a question resolved from
    # history, and starting a turn off an id the browser happened to still hold
    # is how a stale session would spend money. The composer is one keystroke
    # away and says so.
    reason = _undelivered_reason(resp.outcome, resp.detail)
    if reason is not None:
        await _send_error(websocket, reason, "answer_error")
        return

    await _persist_chat_event(
        grpc_pool=grpc_pool,
        task_id=task_id,
        user_id=user_id,
        prompt_request_id=prompt_request_id,
        role="user",
        kind="question_answered",
        content=answer,
        payload_json=json.dumps({"question_id": question_id}),
        # Slot at the end of the current turn — same rationale as in
        # _handle_answer_permission.
        turn_seq=-1,
    )


async def _stream_task_diff_events_to_ws(
    grpc_pool: Any,  # noqa: ANN401
    websocket: WebSocket,
    task_id: str,
) -> None:
    """T-WD-010-bridge — forward task-workspace push events to the WS.

    Subscribes to ``task_workspace.WatchTaskDiff`` (server-streaming
    gRPC) for the lifetime of the WebSocket and emits a
    ``{"type": "task_diff_changed", ...}`` JSON envelope on every
    event the agent's file-watcher fires through NATS.

    Browsers can't speak gRPC; this is the same bridging pattern as
    ``_stream_prompt_events_to_ws`` for the chat path — one bg task
    per long-running stream, cancelled when the socket closes.

    Failure modes (each is a routine occurrence in production):
      * gRPC stream EOF — server-initiated close (idle, restart).
        Logged at debug; the next reconnect re-subscribes.
      * gRPC error — task-workspace-service down or rejecting.  We
        DON'T raise an ``error`` frame to the UI — the diff push
        channel is a UX optimisation, not load-bearing, and a
        permanent error toast for a transient backend hiccup is
        more disruptive than the missing notifications it warns
        about.  The next pull (UI staleTime expiry / mode-switch)
        recovers the diff.
      * WebSocket disconnect — handled by CancelledError, clean exit.
    """
    try:
        async for event in grpc_pool.task_workspace.watch_task_diff(
            WatchTaskDiffRequest(task_id=task_id),
        ):
            envelope = {
                "type": "task_diff_changed",
                "head_sha": event.head_sha,
                "working_tree_hash": event.working_tree_hash,
                "etag": event.etag,
                "at_unix_nanos": event.at_unix_nanos,
            }
            try:
                await websocket.send_json(envelope)
            except Exception:  # noqa: BLE001 — disconnect / closed socket
                # Client gone; drop the rest silently.  Same pattern as
                # the prompt-event bridge.
                return
    except GRPCError as exc:
        logger.debug(
            "WatchTaskDiff stream ended (task_id=%s): %s",
            task_id, exc,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — defensive wrapper
        logger.exception(
            "Unexpected error in WatchTaskDiff bridge (task_id=%s)",
            task_id,
        )


# ---------------------------------------------------------------------------
# WebSocket route
# ---------------------------------------------------------------------------


@router.websocket("/tasks/{task_id}")
async def task_ws(websocket: WebSocket, task_id: str) -> None:
    """Workspace chat WebSocket endpoint.

    Lifecycle:
      1. Accept the socket BEFORE auth so the WS handshake completes
         cleanly; we can then send a clean close-frame on auth failure
         instead of an abrupt 401 that the browser doesn't surface.
      2. Validate JWT + task ownership; close on failure.
      3. Send ``{"type": "auth_ok"}`` so the UI knows the session is live.
      4. Loop on incoming JSON envelopes; dispatch by ``type``.
      5. On disconnect / unhandled exception: cancel all bg tasks +
         close the socket with a code that lets the UI distinguish
         transport vs. application errors.
    """
    await websocket.accept()

    try:
        user_id = _authenticate_ws(websocket)
        await _admit_socket(websocket)
        grpc_pool = websocket.app.state.grpc_pool
        vm_id = await _resolve_task_ownership(
            grpc_pool, task_id, user_id,
        )
    except _WSAuthError as exc:
        with contextlib.suppress(Exception):
            await websocket.send_json({
                "type": "error_auth", "message": exc.reason,
            })
            await websocket.close(code=exc.code, reason=exc.reason)
        return
    except Exception:  # noqa: BLE001 — defensive: never let setup raise
        logger.exception("task_ws setup failed (task_id=%s)", task_id)
        with contextlib.suppress(Exception):
            await websocket.close(
                code=_WS_CLOSE_INTERNAL, reason="internal error",
            )
        return

    # Per-socket id. Several sockets on one task is normal (two browser tabs,
    # a reconnect overlapping its predecessor), and without an id per socket a
    # `connected` line cannot be paired with its `disconnected` — which is
    # exactly what made a leaked socket unreadable in the logs during the
    # 2026-08-17 lost-message incident. `grep -c` on the two lines now answers
    # "is anything leaking?" directly.
    conn_id = uuid.uuid4().hex[:8]
    await websocket.send_json({"type": "auth_ok"})
    logger.info(
        "task_ws connected: conn_id=%s task_id=%s user_id=%s vm_id=%s",
        conn_id, task_id, user_id, vm_id,
    )

    bg_tasks: set[asyncio.Task[None]] = set()
    # prompt_request_ids this socket already has a StreamPromptEvents subscriber
    # for — dedups user_message vs. resume_stream so a reconnecting browser never
    # double-drains the same turn's (single-consumer) event queue.
    subscribed_prids: set[str] = set()

    # Application-level heartbeat — independent of uvicorn's WS-protocol
    # ping/pong (15/30s). Some browsers (Safari 26.4 over LAN observed
    # 2026-04-28) silently drop the WS when no application traffic
    # crosses the channel for ~20-30s, even though the underlying
    # ws-ping is flowing. Sending a small ``{"type":"ping"}`` JSON every
    # 10s keeps the channel "interesting" from the browser's idle-
    # disconnect heuristics' point of view. Frontend ignores unknown
    # types via the default fall-through in ``serverEventToChatEvent``,
    # so no client-side change is required.
    async def _app_heartbeat() -> None:
        try:
            while True:
                await asyncio.sleep(10)
                with contextlib.suppress(Exception):
                    await websocket.send_json({"type": "ping"})
        except asyncio.CancelledError:
            pass

    heartbeat_task = asyncio.create_task(_app_heartbeat())
    bg_tasks.add(heartbeat_task)
    heartbeat_task.add_done_callback(bg_tasks.discard)

    # T-WD-010-bridge — diff push channel.  One per WS lifetime; the
    # task-workspace-service stream is server-streaming so this task
    # sits idle most of the time and emits only when the agent's
    # file-watcher fires.  Cancelled on disconnect via ``bg_tasks``.
    diff_bridge_task = asyncio.create_task(
        _stream_task_diff_events_to_ws(grpc_pool, websocket, task_id),
    )
    bg_tasks.add(diff_bridge_task)
    diff_bridge_task.add_done_callback(bg_tasks.discard)

    try:
        while True:
            try:
                raw = await websocket.receive_text()
            except WebSocketDisconnect:
                return

            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                await _send_error(websocket, "invalid JSON", "invalid_json")
                continue
            if not isinstance(payload, dict):
                await _send_error(
                    websocket, "envelope must be a JSON object", "invalid_envelope",
                )
                continue

            msg_type = payload.get("type", "")
            if msg_type == "user_message":
                await _handle_user_message(
                    grpc_pool, websocket, task_id, vm_id, user_id,
                    payload, bg_tasks, subscribed_prids,
                )
            elif msg_type == "resume_stream":
                await _handle_resume_stream(
                    grpc_pool, websocket, task_id, vm_id, user_id, payload,
                    bg_tasks, subscribed_prids,
                )
            elif msg_type == "cancel":
                await _handle_cancel(grpc_pool, websocket, task_id, payload)
            elif msg_type == "answer_permission":
                await _handle_answer_permission(
                    grpc_pool, websocket, task_id, user_id, payload,
                )
            elif msg_type == "answer_question":
                await _handle_answer_question(
                    grpc_pool, websocket, task_id, user_id, payload,
                )
            else:
                await _send_error(
                    websocket, f"unknown message type: {msg_type!r}",
                    "unknown_type",
                )
    except Exception:  # noqa: BLE001 — final safety net
        logger.exception("task_ws loop crashed (task_id=%s)", task_id)
    finally:
        # Logged BEFORE the awaits below: when the handler itself is being
        # cancelled (shutdown, ASGI abort) `await gather(...)` re-raises
        # CancelledError and everything after it is skipped — which silently
        # produced `connected` lines with no `disconnected` counterpart.
        logger.info(
            "task_ws disconnected: conn_id=%s task_id=%s user_id=%s",
            conn_id, task_id, user_id,
        )
        for task in list(bg_tasks):
            task.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await websocket.close()
