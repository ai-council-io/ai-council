"""RpcRequest builders for the workspace chat dispatch (P6.5, T6.10.d).

Pure helpers, NOT Temporal ``@activity.defn``: each function builds the
JSON-encoded ``RpcRequest`` that ``dispatch_to_agent`` (T3.6.f /
``activities.dispatch_agent``) sends to the council-agent over
agent-gateway.

Why helpers and not activities
------------------------------

The workspace chat flow's four ops (``RunPrompt``, ``CancelTurn``,
``AnswerPermission``, ``AnswerQuestion``) all ride the same
``DispatchToAgent`` transport.  The only thing that varies is which
oneof branch of ``RpcRequest.payload`` we populate.  Wrapping each
op in its own ``@activity.defn`` would just re-export
``dispatch_to_agent`` four times under different names — inflated test
surface, no extra value.  Instead these helpers run inside workflow
signal handlers, which then call the existing ``dispatch_to_agent``
activity once per dispatched op.

The helpers stay deterministic + side-effect-free so a workflow replay
yields identical bytes for the same arguments.  Keeping ``request_id``
out of these helpers (callers pass it in) preserves that property —
``workflow.uuid4()`` is the deterministic source on the workflow side.
"""

from __future__ import annotations

from ai_council_proto.ai_council.agent.v1 import (
    AnswerPermissionRequest,
    AnswerQuestionRequest,
    CancelTurnRequest,
    InterjectRequest,
    PromptAttachment,
    RpcRequest,
    RunPromptRequest,
)


def build_run_prompt_rpc_request(
    *,
    request_id: str,
    task_id: str,
    message: str,
    session_id: str,
    provider: str,
    model: str,
    attachment_paths: list[str],
    mcp_config_path: str,
    system_prompt_override: str = "",
    precommit_command: str = "",
    session_recovery_brief: str = "",
) -> str:
    """Compose a ``RpcRequest.run_prompt`` and return its JSON encoding.

    ``system_prompt_override`` is the mentor/worker dual-session hook: when
    non-empty (a mentor dispatch) the runner uses it as the session's system
    prompt; empty (every worker dispatch) leaves the runner framing default.

    ``session_recovery_brief`` is what the agent falls back on when the
    ``session_id`` it was handed turns out to be dead — the task's own history,
    reconstructed Council-side. It rides along unused on every healthy turn
    because the agent only discovers the session is gone on the VM, mid-turn,
    with no way left to ask for it (ADR-084).

    ``request_id`` is the workspace prompt's correlation id — same value
    api-gateway uses to subscribe via ``agent-gateway.StreamPromptEvents``
    and the same id used by subsequent Cancel / Answer ops to address
    this turn (council-agent's runner_registry is keyed by it).

    ``attachment_paths`` are absolute paths inside the task's stand
    directory.  The first iteration of T6.10 wires this through but
    leaves the actual upload mechanism for T6.10.h — this helper accepts
    paths verbatim so the proto contract is stable.  ``mime_type`` and
    ``original_filename`` are derived heuristically from the path
    basename and extension; the upload path (T6.10.h) will replace this
    with explicit values from the multipart upload metadata.
    """
    attachments = [
        PromptAttachment(
            path=p,
            mime_type=_mime_from_extension(p),
            original_filename=_basename(p),
        )
        for p in attachment_paths
    ]
    rpc_request = RpcRequest(
        request_id=request_id,
        run_prompt=RunPromptRequest(
            task_id=task_id,
            message=message,
            session_id=session_id,
            provider=provider,
            model=model,
            attachments=attachments,
            mcp_config_path=mcp_config_path,
            system_prompt_override=system_prompt_override,
            precommit_command=precommit_command,
            session_recovery_brief=session_recovery_brief,
        ),
    )
    return rpc_request.to_json()


def build_cancel_turn_rpc_request(
    *,
    request_id: str,
    prompt_request_id: str,
) -> str:
    """``RpcRequest.cancel_turn`` for the in-flight prompt at
    ``prompt_request_id``.  ``request_id`` is the dispatch's own
    correlation id — must be unique, distinct from
    ``prompt_request_id`` so agent-gateway's pending-future map sees
    no collision.
    """
    rpc_request = RpcRequest(
        request_id=request_id,
        cancel_turn=CancelTurnRequest(prompt_request_id=prompt_request_id),
    )
    return rpc_request.to_json()


def build_interject_rpc_request(
    *,
    request_id: str,
    prompt_request_id: str,
    content: str,
    message_prompt_request_id: str = "",
) -> str:
    """``RpcRequest.interject`` — the human's words for the turn in flight.

    Same envelope discipline as ``build_cancel_turn_rpc_request``: ``request_id``
    is this dispatch's own correlation id and must differ from
    ``prompt_request_id``, or agent-gateway's pending-future map collides with
    the RunPrompt op still running under that id.

    ``message_prompt_request_id`` is the interjected MESSAGE's own id — the one
    its ``user_message`` chat row already carries. It rides along so a message
    the turn takes but never reads can be handed back and run under that row,
    instead of coming home anonymous and needing a second row for the same
    words.
    """
    rpc_request = RpcRequest(
        request_id=request_id,
        interject=InterjectRequest(
            prompt_request_id=prompt_request_id,
            content=content,
            message_prompt_request_id=message_prompt_request_id,
        ),
    )
    return rpc_request.to_json()


def build_answer_permission_rpc_request(
    *,
    request_id: str,
    prompt_request_id: str,
    permission_request_id: str,
    decision: str,
) -> str:
    """``RpcRequest.answer_permission`` carrying the user's allow/deny."""
    rpc_request = RpcRequest(
        request_id=request_id,
        answer_permission=AnswerPermissionRequest(
            prompt_request_id=prompt_request_id,
            request_id=permission_request_id,
            decision=decision,
        ),
    )
    return rpc_request.to_json()


def build_answer_question_rpc_request(
    *,
    request_id: str,
    prompt_request_id: str,
    question_id: str,
    answer: str,
) -> str:
    """``RpcRequest.answer_question`` carrying the user's free-form
    reply.  Empty ``answer`` is valid per protocol contract."""
    rpc_request = RpcRequest(
        request_id=request_id,
        answer_question=AnswerQuestionRequest(
            prompt_request_id=prompt_request_id,
            question_id=question_id,
            answer=answer,
        ),
    )
    return rpc_request.to_json()


def _basename(path: str) -> str:
    """Last path component without splitting on the host filesystem.

    Workflow code runs deterministically — calling ``pathlib`` or ``os.path``
    is fine here (those are pure-string helpers in CPython), but a manual
    last-segment split keeps the contract obvious and removes any
    Temporal sandbox concern about stdlib boundaries.
    """
    if not path:
        return ""
    # Handle both POSIX + Windows separators; the agent runs on Linux but
    # the path may originate from a UI upload using Windows separators.
    last = max(path.rfind("/"), path.rfind("\\"))
    return path[last + 1 :] if last >= 0 else path


# Conservative MIME guesser — small whitelist, ``application/octet-stream``
# fallback.  T6.10.h replaces this with explicit metadata from the
# multipart upload, so the lookup table is intentionally minimal.
_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".json": "application/json",
    ".csv": "text/csv",
}


def _mime_from_extension(path: str) -> str:
    if not path:
        return "application/octet-stream"
    dot = path.rfind(".")
    if dot < 0:
        return "application/octet-stream"
    return _MIME_BY_EXT.get(path[dot:].lower(), "application/octet-stream")


__all__ = [
    "build_answer_permission_rpc_request",
    "build_answer_question_rpc_request",
    "build_cancel_turn_rpc_request",
    "build_interject_rpc_request",
    "build_run_prompt_rpc_request",
]
