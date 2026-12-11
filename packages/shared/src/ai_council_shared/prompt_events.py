"""Shared projection of a workspace ``PromptEvent`` into chat-persistence shape.

Single source of truth for the ``(event_kind, payload_json)`` envelope that
feeds ``state-service.RecordPromptEvents``. Both producers use it so the
state-service parser can never drift from one of them:

* **agent-gateway** persists every event server-side (always-on, decoupled
  from any UI WebSocket) — the authoritative chat-history writer.
* **api-gateway** uses the same projection for the live WebSocket display.

State-service owns the role/kind aggregation rules; this module is a pure
projection of the proto oneof into a dict.
"""
from __future__ import annotations

from typing import Any

# --- Deferral vocabulary (``RunPromptResponse.deferred_reason``) ----------- #
#
# A turn that never ran is NOT a finished turn. The agent says so with one of
# these reasons and emits no terminal event; the workflow — which owns the
# queue — keeps the prompt and re-dispatches it. Shared here because a typo on
# either side would silently turn "not run yet" back into "done", which is the
# exact shape of the bug this vocabulary exists to prevent.

#: A Claude sign-in card is already open in another turn and holds the
#: credentials lock, so this turn could not even ask.
DEFER_SIGN_IN_IN_PROGRESS = "sign_in_in_progress"


def current_oneof(msg: object, group: str) -> str | None:
    """Return the active oneof branch name on ``msg`` for ``group``.

    betterproto raises ``AttributeError`` on access of a non-active oneof
    field, so ``if msg.foo is not None`` doesn't work — read the
    ``_group_current`` bookkeeping dict the runtime maintains instead.
    """
    groups = getattr(msg, "_group_current", None)
    if isinstance(groups, dict):
        return groups.get(group)
    return None


def run_prompt_was_deferred(rpc_response: object) -> bool:
    """True when this RunPrompt reply says the turn never started.

    A deferral is the ABSENCE of an outcome, so it must not be recorded as one:
    the turn keeps no tombstone, and the re-dispatch Council sends under the
    same request_id arms a fresh turn instead of being handed the old "not now"
    forever. Getting this wrong is silent — the prompt simply never runs.
    """
    if current_oneof(rpc_response, "payload") != "run_prompt":
        return False
    run = getattr(rpc_response, "run_prompt", None)
    return bool(getattr(run, "deferred_reason", ""))


def is_armed_worker_run_prompt(rpc_request: object) -> bool:
    """True when this op is a genuine workspace user turn.

    A workspace turn is the only op that arms the idle watchdog and travels
    without an absolute deadline: it streams events, may park for days
    waiting on a human answer, and its lifetime is bounded by silence, not
    wall-clock. Mentor/analysis ``run_prompt`` calls carry a
    ``system_prompt_override`` and remain ordinary deadline-bound ops, as
    does every other payload branch.

    Shared by the agent-gateway dispatch handler and the orchestrator
    dispatch activity so the arming condition can never drift between them.
    """
    if current_oneof(rpc_request, "payload") != "run_prompt":
        return False
    run_prompt = getattr(rpc_request, "run_prompt", None)
    return run_prompt is not None and not run_prompt.system_prompt_override


#: The kinds one model's tokens are counted in (``agent.v1.ModelTokens``), as a row stores them.
TOKEN_KINDS = (
    "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens",
    "cache_creation_five_minute_tokens", "cache_creation_one_hour_tokens", "thinking_tokens",
)


def tokens_payload(usage: Any) -> dict[str, Any]:  # noqa: ANN401 — betterproto TokenUsage
    """An event's tokens as a row stores them: ``{"reported", "models": [{"model", <kind>: n}]}``.

    The one shape every reader of a turn's spend gets — the budget's sum (state-service
    ``get_task_token_summary``), the live stream and the history the UI hydrates. ``reported`` false is a
    spend nobody measured, not a zero. No price (owner decision 2026-10-28).
    """
    models = [{"model": m.model, **{k: int(getattr(m, k)) for k in TOKEN_KINDS}} for m in usage.models]
    return {"reported": bool(usage.reported), "models": models}


def prompt_event_payload(event: Any, branch: str) -> dict[str, Any]:  # noqa: ANN401 — betterproto PromptEvent
    """Project the active ``PromptEvent`` oneof branch into a plain dict.

    Pure projection — state-service decides what role/kind/row each shape
    maps to. ``turn_complete`` and ``error`` carry the tokens they spent (``tokens_payload``),
    so the budget can sum the rows and the history shows them after a reload.
    """
    if branch in ("text_delta", "thinking_delta"):
        sub = getattr(event, branch, None)
        return {"text": getattr(sub, "text", "") if sub is not None else ""}
    if branch == "tool_start":
        ts = event.tool_start
        return {
            "tool_use_id": ts.tool_use_id,
            "tool": ts.tool,
            "input_json": ts.input_json,
        }
    if branch == "tool_result":
        tr = event.tool_result
        return {
            "tool_use_id": tr.tool_use_id,
            "content": tr.content,
            "is_error": tr.is_error,
        }
    if branch == "permission_request":
        pr = event.permission_request
        return {
            "request_id": pr.request_id,
            "prompt": pr.prompt,
            "destructive": pr.destructive,
        }
    if branch == "question_raised":
        qr = event.question_raised
        return {"question_id": qr.question_id, "question": qr.question}
    if branch == "question_outcome":
        qo = event.question_outcome
        return {
            "question_id": qo.question_id,
            "status": qo.status,
            "message": qo.message,
        }
    if branch == "turn_complete":
        tc = event.turn_complete
        return {
            "session_id": tc.session_id,
            "tokens": tokens_payload(tc.usage),
            "duration_ms": tc.duration_ms,
        }
    if branch == "error":
        err = event.error
        return {"message": err.message, "code": err.code, "tokens": tokens_payload(err.usage)}
    if branch == "warning":
        wrn = event.warning
        return {"message": wrn.message, "code": wrn.code}
    if branch == "session_started":
        ss = event.session_started
        return {"session_id": ss.session_id, "model": ss.model}
    if branch == "mentor_message":
        mm = event.mentor_message
        return {"variant": mm.variant, "content": mm.content}
    return {}
