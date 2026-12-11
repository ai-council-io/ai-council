"""The AI-chat RPCs: conversations, their messages, the fork, the shared read by public token and the
artifacts (ADR-043).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AppendConversationMessageRequest,
    AppendConversationMessageResponse,
    AppendConversationMessagesRequest,
    AppendConversationMessagesResponse,
    CreateConversationArtifactRequest,
    CreateConversationArtifactResponse,
    CreateConversationRequest,
    CreateConversationResponse,
    DeleteConversationRequest,
    DeleteConversationResponse,
    ForkConversationRequest,
    ForkConversationResponse,
    GetConversationArtifactRequest,
    GetConversationArtifactResponse,
    GetConversationByPublicTokenRequest,
    GetConversationByPublicTokenResponse,
    GetConversationRequest,
    GetConversationResponse,
    ListConversationArtifactsRequest,
    ListConversationArtifactsResponse,
    ListConversationMessagesRequest,
    ListConversationMessagesResponse,
    ListConversationsRequest,
    ListConversationsResponse,
    UpdateConversationRequest,
    UpdateConversationResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    Conversation as ProtoConversation,
)
from ai_council_proto.ai_council.state.v1 import (
    ConversationArtifact as ProtoConversationArtifact,
)
from ai_council_proto.ai_council.state.v1 import (
    ConversationMessage as ProtoConversationMessage,
)

from state_service.conversation_storage import ConversationTurnInFlightError
from state_service.models import (
    Conversation,
    ConversationArtifact,
    ConversationMessage,
)
from state_service.request_checks import _decode_optional_json

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _conversation_to_proto(row: Conversation) -> ProtoConversation:
    """Map ORM :class:`Conversation` → proto ``Conversation`` (migration 025)."""
    return ProtoConversation(
        id=row.id,
        user_id=row.user_id,
        project_id=row.project_id,
        title=row.title,
        is_snapshot=row.is_snapshot,
        public_token=row.public_token or "",
        forked_from_conversation_id=row.forked_from_conversation_id or "",
        forked_from_user_id=row.forked_from_user_id or "",
        created_at=Timestamp(
            seconds=int(row.created_at.timestamp()) if row.created_at else 0,
        ),
        updated_at=Timestamp(
            seconds=int(row.updated_at.timestamp()) if row.updated_at else 0,
        ),
    )


def _conversation_message_to_proto(
    row: ConversationMessage,
) -> ProtoConversationMessage:
    """Map ORM :class:`ConversationMessage` → proto ``ConversationMessage``.

    ``payload`` / ``attachments`` JSONB columns are serialised back to JSON
    strings so the proto contract stays schema-free.
    """
    return ProtoConversationMessage(
        id=row.id,
        conversation_id=row.conversation_id,
        user_id=row.user_id,
        project_id=row.project_id,
        prompt_request_id=row.prompt_request_id or "",
        role=row.role,
        kind=row.kind,
        content=row.content or "",
        payload_json=json.dumps(row.payload) if row.payload is not None else "",
        attachments_json=(
            json.dumps(row.attachments) if row.attachments is not None else ""
        ),
        seq=row.seq,
        turn_seq=row.turn_seq,
        created_at=Timestamp(
            seconds=int(row.created_at.timestamp()) if row.created_at else 0,
        ),
    )


def _conversation_artifact_to_proto(
    row: ConversationArtifact,
    *,
    include_content: bool,
) -> ProtoConversationArtifact:
    """Map ORM :class:`ConversationArtifact` → proto.

    ``include_content=False`` omits the bytes — used by Create (echo metadata)
    and List (metadata-only) so a multi-MB blob is not serialised onto the
    wire when only the id / filename / size is needed. Only the download path
    (``GetConversationArtifact``) sends ``content``.
    """
    return ProtoConversationArtifact(
        id=row.id,
        conversation_id=row.conversation_id,
        user_id=row.user_id,
        project_id=row.project_id,
        company_id=row.company_id or "",
        message_seq=row.message_seq,
        filename=row.filename,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        content=row.content if include_content else b"",
        created_at=Timestamp(
            seconds=int(row.created_at.timestamp()) if row.created_at else 0,
        ),
    )


class ConversationRpcs:
    """Conversation CRUD, messages, fork, public-token read and artifacts of the AI chat."""

    _repo: StateRepository

    async def create_conversation(
        self,
        create_conversation_request: CreateConversationRequest,
    ) -> CreateConversationResponse:
        """Create a new live conversation owned by ``user_id``."""
        req = create_conversation_request
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        title = (req.title or "").strip()[:200]
        row = await self._repo.create_conversation(
            user_id=req.user_id,
            project_id=req.project_id,
            title=title,
        )
        return CreateConversationResponse(conversation=_conversation_to_proto(row))

    async def get_conversation(
        self,
        get_conversation_request: GetConversationRequest,
    ) -> GetConversationResponse:
        """Fetch one conversation. ``NOT_FOUND`` on miss / owner mismatch.

        Empty ``user_id`` bypasses the ownership scope — reserved for the
        public-token read path, which has no authenticated user.
        """
        req = get_conversation_request
        if not req.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        row = await self._repo.get_conversation(
            conversation_id=req.conversation_id,
            user_id=req.user_id or None,
        )
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "conversation not found",
            )
        return GetConversationResponse(conversation=_conversation_to_proto(row))

    async def list_conversations(
        self,
        list_conversations_request: ListConversationsRequest,
    ) -> ListConversationsResponse:
        """List a user's live conversations for a project, newest-updated first."""
        req = list_conversations_request
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        limit = req.limit if req.limit > 0 else 200
        limit = min(limit, 500)
        rows = await self._repo.list_conversations(
            user_id=req.user_id,
            project_id=req.project_id,
            limit=limit,
        )
        return ListConversationsResponse(
            conversations=[_conversation_to_proto(r) for r in rows],
        )

    async def update_conversation(
        self,
        update_conversation_request: UpdateConversationRequest,
    ) -> UpdateConversationResponse:
        """Rename a conversation. ``NOT_FOUND`` on miss / owner mismatch."""
        req = update_conversation_request
        if not req.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        title = (req.title or "").strip()[:200]
        if not title:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "title is required",
            )
        row = await self._repo.update_conversation(
            conversation_id=req.conversation_id,
            user_id=req.user_id,
            title=title,
        )
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "conversation not found",
            )
        return UpdateConversationResponse(conversation=_conversation_to_proto(row))

    async def delete_conversation(
        self,
        delete_conversation_request: DeleteConversationRequest,
    ) -> DeleteConversationResponse:
        """Delete a conversation (CASCADE drops its messages). Owner-scoped."""
        req = delete_conversation_request
        if not req.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        deleted = await self._repo.delete_conversation(
            conversation_id=req.conversation_id,
            user_id=req.user_id,
        )
        return DeleteConversationResponse(deleted=deleted)

    async def append_conversation_message(
        self,
        append_conversation_message_request: AppendConversationMessageRequest,
    ) -> AppendConversationMessageResponse:
        """Persist one conversation message row (best-effort no-op on miss)."""
        msg = append_conversation_message_request.message
        if not msg.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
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
        row = await self._repo.append_conversation_message(
            conversation_id=msg.conversation_id,
            user_id=msg.user_id,
            role=msg.role,
            kind=msg.kind,
            content=msg.content or None,
            payload=payload if isinstance(payload, dict) else None,
            attachments=attachments_raw,
            prompt_request_id=msg.prompt_request_id or None,
            turn_seq=int(msg.turn_seq),
        )
        if row is None:
            return AppendConversationMessageResponse()
        return AppendConversationMessageResponse(
            message=_conversation_message_to_proto(row),
        )

    async def append_conversation_messages(
        self,
        append_conversation_messages_request: AppendConversationMessagesRequest,
    ) -> AppendConversationMessagesResponse:
        """Persist several conversation rows in one transaction (turn flush).

        Every row must carry the same ``conversation_id`` / ``user_id``; the
        first row's pair scopes the write and any divergent row is rejected.
        """
        rows_in = list(append_conversation_messages_request.messages)
        if not rows_in:
            return AppendConversationMessagesResponse()
        conversation_id = rows_in[0].conversation_id
        user_id = rows_in[0].user_id
        if not conversation_id or not user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id and user_id are required",
            )
        specs: list[dict[str, Any]] = []
        for m in rows_in:
            if m.conversation_id != conversation_id or m.user_id != user_id:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "all messages must share conversation_id and user_id",
                )
            if not m.role or not m.kind:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "role and kind are required on every message",
                )
            payload = _decode_optional_json(m.payload_json, "payload_json")
            attachments_raw = _decode_optional_json(
                m.attachments_json, "attachments_json",
            )
            if attachments_raw is not None and not isinstance(attachments_raw, list):
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "attachments_json must encode a JSON list",
                )
            specs.append({
                "role": m.role,
                "kind": m.kind,
                "content": m.content or None,
                "payload": payload if isinstance(payload, dict) else None,
                "attachments": attachments_raw,
                "prompt_request_id": m.prompt_request_id or None,
                "turn_seq": int(m.turn_seq),
            })
        rows = await self._repo.append_conversation_messages(
            conversation_id=conversation_id,
            user_id=user_id,
            messages=specs,
        )
        return AppendConversationMessagesResponse(
            messages=[_conversation_message_to_proto(r) for r in rows],
        )

    async def list_conversation_messages(
        self,
        list_conversation_messages_request: ListConversationMessagesRequest,
    ) -> ListConversationMessagesResponse:
        """Read a conversation in one of three shapes — tail, page back, delta.

        Empty ``user_id`` bypasses the ownership scope (public-token path).
        The cursors are mutually exclusive: a caller that asked two questions
        cannot know which answer it is rendering.
        """
        req = list_conversation_messages_request
        if not req.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        if req.before_seq > 0 and req.since_seq > 0:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "before_seq and since_seq are mutually exclusive",
            )
        limit = req.limit if req.limit > 0 else 1000
        limit = min(limit, 5000)
        page = await self._repo.list_conversation_messages(
            conversation_id=req.conversation_id,
            user_id=req.user_id or None,
            limit=limit,
            before_seq=req.before_seq,
            since_seq=req.since_seq,
        )
        return ListConversationMessagesResponse(
            messages=[_conversation_message_to_proto(r) for r in page.messages],
            has_more_before=page.has_more_before,
            oldest_seq=page.oldest_seq,
            latest_seq=page.latest_seq,
            total_count=page.total_count,
        )

    async def fork_conversation(
        self,
        fork_conversation_request: ForkConversationRequest,
    ) -> ForkConversationResponse:
        """Deep-copy a conversation into a new one. ``NOT_FOUND`` on miss."""
        req = fork_conversation_request
        if not req.source_conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "source_conversation_id is required",
            )
        if not req.target_user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "target_user_id is required",
            )
        if req.as_snapshot and not req.public_token:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "public_token is required when as_snapshot is set",
            )
        try:
            row = await self._repo.fork_conversation(
                source_conversation_id=req.source_conversation_id,
                target_user_id=req.target_user_id,
                actor_user_id=req.actor_user_id or req.target_user_id,
                as_snapshot=req.as_snapshot,
                public_token=req.public_token or None,
                title=(req.title or "").strip()[:200] or None,
            )
        except ConversationTurnInFlightError as exc:
            # The user-facing message is the API contract: api-gateway maps
            # FAILED_PRECONDITION → 409 with this detail and the UI shows it
            # to the user verbatim.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "Wait for the AI response to finish before sharing this "
                "conversation.",
            ) from exc
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "source conversation not found",
            )
        return ForkConversationResponse(conversation=_conversation_to_proto(row))

    async def get_conversation_by_public_token(
        self,
        get_conversation_by_public_token_request: (
            GetConversationByPublicTokenRequest
        ),
    ) -> GetConversationByPublicTokenResponse:
        """Resolve a link-share snapshot by token. ``NOT_FOUND`` on miss."""
        req = get_conversation_by_public_token_request
        if not req.public_token:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "public_token is required",
            )
        row = await self._repo.get_conversation_by_public_token(req.public_token)
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "shared conversation not found",
            )
        return GetConversationByPublicTokenResponse(
            conversation=_conversation_to_proto(row),
        )

    async def create_conversation_artifact(
        self,
        create_conversation_artifact_request: CreateConversationArtifactRequest,
    ) -> CreateConversationArtifactResponse:
        """Store one agent-generated artifact under a conversation.

        ``user_id`` / ``project_id`` / ``company_id`` are resolved from the
        parent conversation (the caller cannot spoof them). ``NOT_FOUND`` when
        the conversation is missing; the metadata is echoed back WITHOUT the
        bytes.
        """
        art = create_conversation_artifact_request.artifact
        if not art.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        if not art.filename:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "filename is required",
            )
        if not art.content:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "content is required",
            )
        row = await self._repo.create_conversation_artifact(
            conversation_id=art.conversation_id,
            filename=art.filename,
            content=bytes(art.content),
            mime_type=art.mime_type,
            message_seq=art.message_seq,
        )
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "conversation not found",
            )
        return CreateConversationArtifactResponse(
            artifact=_conversation_artifact_to_proto(row, include_content=False),
        )

    async def get_conversation_artifact(
        self,
        get_conversation_artifact_request: GetConversationArtifactRequest,
    ) -> GetConversationArtifactResponse:
        """Fetch one artifact WITH its bytes, scoped to a conversation.

        ``NOT_FOUND`` on unknown id or conversation mismatch — the gateway maps
        it to a 404 (existence hiding).
        """
        req = get_conversation_artifact_request
        if not req.artifact_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "artifact_id is required",
            )
        if not req.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        row = await self._repo.get_conversation_artifact(
            artifact_id=req.artifact_id,
            conversation_id=req.conversation_id,
        )
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "artifact not found",
            )
        return GetConversationArtifactResponse(
            artifact=_conversation_artifact_to_proto(row, include_content=True),
        )

    async def list_conversation_artifacts(
        self,
        list_conversation_artifacts_request: ListConversationArtifactsRequest,
    ) -> ListConversationArtifactsResponse:
        """List a conversation's artifacts (metadata only), newest first."""
        req = list_conversation_artifacts_request
        if not req.conversation_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "conversation_id is required",
            )
        rows = await self._repo.list_conversation_artifacts(
            conversation_id=req.conversation_id,
        )
        return ListConversationArtifactsResponse(
            artifacts=[
                _conversation_artifact_to_proto(r, include_content=False)
                for r in rows
            ],
        )
