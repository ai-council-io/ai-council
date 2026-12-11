"""The task chat RPCs: appending a row, recording a turn's prompt events, windowed reads, a turn's rows
and the token summary (ADR-043).
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AppendChatMessageRequest,
    AppendChatMessageResponse,
    FindChatRowsByQuestionRequest,
    FindChatRowsByQuestionResponse,
    GetTaskTokenSummaryRequest,
    GetTaskTokenSummaryResponse,
    GetTurnChatRowsRequest,
    GetTurnChatRowsResponse,
    ListChatMessagesRequest,
    ListChatMessagesResponse,
    PromptChatEventEnvelope,
    RecordPromptEventsResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ChatMessage as ProtoChatMessage,
)

from state_service.models import (
    ChatMessage,
)
from state_service.request_checks import _decode_optional_json

if TYPE_CHECKING:
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)


def _chat_message_to_proto(row: ChatMessage) -> ProtoChatMessage:
    """Map ORM :class:`ChatMessage` → proto ``ChatMessage`` (migration 019).

    ``payload`` and ``attachments`` are JSONB columns — we serialise back
    to JSON strings for the wire shape so the proto contract stays
    schema-free (any new payload key works without a proto change).
    """
    return ProtoChatMessage(
        id=row.id,
        task_id=row.task_id,
        user_id=row.user_id,
        project_id=row.project_id,
        session_id=row.session_id or "",
        prompt_request_id=row.prompt_request_id or "",
        role=row.role,
        kind=row.kind,
        content=row.content or "",
        payload_json=json.dumps(row.payload) if row.payload is not None else "",
        attachments_json=(
            json.dumps(row.attachments) if row.attachments is not None else ""
        ),
        seq=row.seq,
        change_seq=row.change_seq,
        turn_seq=row.turn_seq,
        created_at=Timestamp(
            seconds=int(row.created_at.timestamp()) if row.created_at else 0,
        ),
    )


class ChatRpcs:
    """Chat rows, prompt events, transcript reads and the token summary of a task."""

    _repo: StateRepository

    async def append_chat_message(
        self,
        append_chat_message_request: AppendChatMessageRequest,
    ) -> AppendChatMessageResponse:
        """Persist one chat row.

        The wire ``ChatMessage`` carries the new row's content; ``id``,
        ``seq``, ``created_at``, and ``project_id`` are server-side —
        the gateway never has to forward project_id (state-service
        resolves it from the parent task row) and any value sent in
        those fields is ignored.

        ``turn_seq`` semantics:
          * 0  — explicit position (used for ``user_message`` which
                 is always first in a turn).
          * -1 — server picks ``MAX(turn_seq) + 1`` for the given
                 ``prompt_request_id`` (used by permission_resolved /
                 question_answered which slot at the end).
        """
        msg = append_chat_message_request.message
        if not msg.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not msg.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        if not msg.role:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "role is required",
            )
        if not msg.kind:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "kind is required",
            )

        payload = _decode_optional_json(msg.payload_json, "payload_json")
        attachments_raw = _decode_optional_json(
            msg.attachments_json, "attachments_json",
        )
        if attachments_raw is not None and not isinstance(attachments_raw, list):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "attachments_json must encode a JSON list",
            )

        row = await self._repo.append_chat_message(
            task_id=msg.task_id,
            user_id=msg.user_id,
            role=msg.role,
            kind=msg.kind,
            content=msg.content or None,
            payload=payload if isinstance(payload, dict) else None,
            attachments=attachments_raw,
            prompt_request_id=msg.prompt_request_id or None,
            turn_seq=int(msg.turn_seq),
            session_id=msg.session_id or None,
        )
        if row is None:
            # Task missing or owner mismatch — empty response is an
            # idempotent no-op for callers (best-effort persistence).
            return AppendChatMessageResponse()
        return AppendChatMessageResponse(message=_chat_message_to_proto(row))

    async def record_prompt_events(
        self,
        prompt_chat_event_envelope_iterator: AsyncIterator[
            PromptChatEventEnvelope
        ],
    ) -> RecordPromptEventsResponse:
        """Persist a stream of agent ``PromptEvent`` envelopes for one turn.

        Owns ALL chat-row aggregation rules:

        * ``text_delta`` / ``thinking_delta`` chunks accumulate into a
          server-side text buffer; flushed as one ``assistant_text`` row
          when a non-text event arrives (so text and tool calls keep
          their relative order in the persisted log) or on stream end.
        * ``tool_start`` / ``tool_result`` / ``permission_request`` /
          ``question_raised`` / ``question_outcome`` / ``error`` /
          ``warning`` / ``turn_complete`` → individual rows with the right
          role + payload shape.
        * ``session_started`` / ``rate_limit_status`` → no chat row
          (session_id is on the task; rate_limit is UI-only banner).

        Server-assigned ``turn_seq`` is monotonic per stream starting
        at 1 (turn_seq=0 is reserved for the user_message that the
        gateway persists separately on inbound). Persistence failures
        are logged but never propagated — the gateway's own live
        forwarding to the WebSocket continues unaffected.
        """
        first = True
        task_id = ""
        user_id = ""
        prompt_request_id = ""
        text_buffer: list[str] = []
        rows_persisted = 0

        async def _flush_text() -> None:
            nonlocal rows_persisted
            if not text_buffer:
                return
            text = "".join(text_buffer)
            text_buffer.clear()
            try:
                row = await self._repo.append_chat_message(
                    task_id=task_id,
                    user_id=user_id,
                    role="assistant",
                    kind="assistant_text",
                    content=text,
                    prompt_request_id=prompt_request_id or None,
                    turn_seq=-1,  # server picks max+1
                )
                if row is not None:
                    rows_persisted += 1
            except Exception:
                logger.warning(
                    "record_prompt_events: assistant_text flush failed "
                    "(task=%s, prompt=%s)",
                    task_id, prompt_request_id, exc_info=True,
                )

        async def _persist_event(role: str, kind: str,
                                  content: str | None,
                                  payload: dict[str, Any] | None) -> None:
            nonlocal rows_persisted
            try:
                row = await self._repo.append_chat_message(
                    task_id=task_id,
                    user_id=user_id,
                    role=role,
                    kind=kind,
                    content=content,
                    payload=payload,
                    prompt_request_id=prompt_request_id or None,
                    turn_seq=-1,  # server picks max+1
                )
                if row is not None:
                    rows_persisted += 1
            except Exception:
                logger.warning(
                    "record_prompt_events: %s persist failed "
                    "(task=%s, prompt=%s)",
                    kind, task_id, prompt_request_id, exc_info=True,
                )

        # Once a turn terminalizes, a later interactive event (notably a
        # ``question_raised`` the worker emits AFTER ``turn_complete`` — a control-
        # protocol race) must NOT be persisted: a post-terminal question row revives
        # the finished turn in the UI into a perpetual ``awaiting`` that wedges the
        # chat input. Drop it at the source. (The frontend ``settledTurns`` guard is
        # the belt-and-suspenders for any event that arrives on a separate stream.)
        terminal_seen = False
        async for envelope in prompt_chat_event_envelope_iterator:
            if first:
                # First envelope locks the (task, user, prompt) scope
                # for the rest of the stream. Subsequent envelopes may
                # repeat these fields; we ignore them — first wins.
                task_id = envelope.task_id
                user_id = envelope.user_id
                prompt_request_id = envelope.prompt_request_id
                first = False
                # Server-side producers (agent-gateway) send task_id only and
                # leave user_id empty — derive the owner from the task row so
                # the denormalised chat_messages.user_id stays correct without
                # the gateway needing to know it.
                if task_id and not user_id:
                    task = await self._repo.get_task(task_id)
                    user_id = task.user_id if task is not None else ""
                if not task_id or not user_id:
                    logger.warning(
                        "record_prompt_events: first envelope missing "
                        "task_id / user_id — closing stream",
                    )
                    return RecordPromptEventsResponse(rows_persisted=0)

            kind_branch = envelope.event_kind
            if kind_branch in ("text_delta", "thinking_delta"):
                payload = _decode_optional_json(
                    envelope.payload_json, "payload_json",
                )
                if isinstance(payload, dict):
                    text = payload.get("text", "")
                    if isinstance(text, str) and text:
                        text_buffer.append(text)
                continue

            # Any non-text event flushes the accumulated text first.
            await _flush_text()

            payload = _decode_optional_json(
                envelope.payload_json, "payload_json",
            )
            payload_dict = payload if isinstance(payload, dict) else {}

            # An interactive request that arrives AFTER the turn already
            # terminalized is a control-protocol artifact — persisting it would
            # wedge the chat (post-terminal question → perpetual awaiting). Drop it.
            if kind_branch in ("question_raised", "permission_request") and terminal_seen:
                logger.warning(
                    "record_prompt_events: dropping post-terminal %s "
                    "(task=%s, prompt=%s) — turn already completed",
                    kind_branch, task_id, prompt_request_id,
                )
                continue

            if kind_branch == "tool_start":
                await _persist_event(
                    role="assistant", kind="tool_start",
                    content=None, payload=payload_dict,
                )
            elif kind_branch == "tool_result":
                await _persist_event(
                    role="tool", kind="tool_result",
                    content=str(payload_dict.get("content", "")),
                    payload={
                        "tool_use_id": payload_dict.get("tool_use_id", ""),
                        "is_error": bool(payload_dict.get("is_error", False)),
                    },
                )
            elif kind_branch == "permission_request":
                await _persist_event(
                    role="assistant", kind="permission_request",
                    content=str(payload_dict.get("prompt", "")),
                    payload={
                        "request_id": payload_dict.get("request_id", ""),
                        "destructive": bool(
                            payload_dict.get("destructive", False),
                        ),
                    },
                )
            elif kind_branch == "question_raised":
                await _persist_event(
                    role="assistant", kind="question_raised",
                    content=str(payload_dict.get("question", "")),
                    payload={
                        "question_id": payload_dict.get("question_id", ""),
                    },
                )
            elif kind_branch == "question_outcome":
                # The verdict on an earlier card. Deliberately NOT in the
                # post-terminal drop set above: it RESOLVES a card rather than
                # opening one, and a dropped verdict leaves that card claiming
                # "checking…" forever.
                await _persist_event(
                    role="assistant", kind="question_outcome",
                    content=str(payload_dict.get("message", "")),
                    payload={
                        "question_id": payload_dict.get("question_id", ""),
                        "status": payload_dict.get("status", ""),
                    },
                )
            elif kind_branch == "turn_complete":
                await _persist_event(
                    role="system", kind="turn_complete",
                    content=None, payload=payload_dict,
                )
                terminal_seen = True
            elif kind_branch == "error":
                await _persist_event(
                    role="system", kind="error",
                    content=str(payload_dict.get("message", "")),
                    payload={"code": payload_dict.get("code", "")},
                )
                terminal_seen = True
            elif kind_branch == "warning":
                await _persist_event(
                    role="system", kind="warning",
                    content=str(payload_dict.get("message", "")),
                    payload={"code": payload_dict.get("code", "")},
                )
            elif kind_branch == "mentor_message":
                # Live mentor intervention (agent-side gate). Map the variant to
                # the same row kinds the UI already renders on hydration.
                variant = str(payload_dict.get("variant", "note"))
                kind_by_variant = {
                    "improved": "mentor_message",
                    "note": "mentor_note",
                    "review_ok": "mentor_review_ok",
                }
                await _persist_event(
                    role="mentor",
                    kind=kind_by_variant.get(variant, "mentor_note"),
                    content=str(payload_dict.get("content", "")),
                    payload={"variant": variant},
                )
            # session_started and rate_limit_status are intentionally
            # not persisted — session_id lives on the task row,
            # rate_limit is UI banner state.

        # Stream EOF — flush any trailing text buffer.
        await _flush_text()
        return RecordPromptEventsResponse(rows_persisted=rows_persisted)

    async def list_chat_messages(
        self,
        list_chat_messages_request: ListChatMessagesRequest,
    ) -> ListChatMessagesResponse:
        """Read a task's transcript — tail, page back, or delta.

        Which shape runs is decided by the cursors; see the proto docs.
        """
        req = list_chat_messages_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        # Rejected rather than resolved by precedence. "The rows before seq
        # N" and "the rows changed since revision M" are different questions,
        # and a caller asking both does not know which answer it is about to
        # render — silently picking one would surface as missing history much
        # later and far from here.
        if req.before_seq > 0 and req.since_change_seq > 0:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "before_seq and since_change_seq are mutually exclusive",
            )
        # Default 500, clamp to [1, 2000]. ``limit=0`` (proto default for
        # uninitialised int) becomes the default. The clamp is a guard on the
        # tail, NOT the way to read a long transcript — that is what
        # ``before_seq`` is for.
        limit = req.limit if req.limit > 0 else 500
        limit = min(limit, 2000)
        page = await self._repo.list_chat_messages(
            task_id=req.task_id,
            user_id=req.user_id,
            limit=limit,
            before_seq=req.before_seq,
            since_change_seq=req.since_change_seq,
        )
        return ListChatMessagesResponse(
            messages=[_chat_message_to_proto(r) for r in page.messages],
            has_more_before=page.has_more_before,
            oldest_seq=page.oldest_seq,
            latest_change_seq=page.latest_change_seq,
            total_count=page.total_count,
        )

    async def get_turn_chat_rows(
        self,
        get_turn_chat_rows_request: GetTurnChatRowsRequest,
    ) -> GetTurnChatRowsResponse:
        """Every row of one turn, however deep in the transcript it sits."""
        req = get_turn_chat_rows_request
        if not req.task_id or not req.user_id or not req.prompt_request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_id, user_id and prompt_request_id are required",
            )
        rows = await self._repo.get_turn_chat_rows(
            task_id=req.task_id,
            user_id=req.user_id,
            prompt_request_id=req.prompt_request_id,
        )
        return GetTurnChatRowsResponse(
            messages=[_chat_message_to_proto(r) for r in rows],
        )

    async def find_chat_rows_by_question(
        self,
        find_chat_rows_by_question_request: FindChatRowsByQuestionRequest,
    ) -> FindChatRowsByQuestionResponse:
        """Every row of a task carrying a given ``question_id``."""
        req = find_chat_rows_by_question_request
        if not req.task_id or not req.user_id or not req.question_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_id, user_id and question_id are required",
            )
        rows = await self._repo.find_chat_rows_by_question(
            task_id=req.task_id,
            user_id=req.user_id,
            question_id=req.question_id,
        )
        return FindChatRowsByQuestionResponse(
            messages=[_chat_message_to_proto(r) for r in rows],
        )

    async def get_task_token_summary(
        self,
        get_task_token_summary_request: GetTaskTokenSummaryRequest,
    ) -> GetTaskTokenSummaryResponse:
        """The tokens a task's turns spent so far, by kind (``state_service.token_summary``)."""
        req = get_task_token_summary_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        summary = await self._repo.get_task_token_summary(req.task_id)
        return GetTaskTokenSummaryResponse(**dataclasses.asdict(summary))
