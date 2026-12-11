"""Pydantic schemas for AI Chat conversation REST endpoints (migration 025).

Thin REST ↔ gRPC shapes for the persistent, shareable AI Chat:
per-user conversation history, message persistence, and share/fork
(email + link) between users.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ConversationOut(BaseModel):
    """One AI-chat conversation (UI-facing).

    ``shared_by_email`` is resolved at the gateway from ``forked_from_user_id``
    for the "shared by" badge; empty on originals or when the sharer was
    deleted. ``public_token`` is non-empty only on link-share snapshots.
    """

    id: str
    user_id: str
    project_id: str
    title: str
    is_snapshot: bool = False
    public_token: str = ""
    forked_from_conversation_id: str = ""
    forked_from_user_id: str = ""
    shared_by_email: str = ""
    created_at: int = Field(0, description="Unix epoch seconds")
    updated_at: int = Field(0, description="Unix epoch seconds")


class ConversationListResponse(BaseModel):
    conversations: list[ConversationOut]


class CreateConversationRequestBody(BaseModel):
    project_id: str
    title: str = ""


class UpdateConversationRequestBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class DeleteConversationResponseBody(BaseModel):
    deleted: bool


class ConversationMessageOut(BaseModel):
    """One persisted conversation message row (UI-facing).

    ``payload`` / ``attachments`` are pre-decoded from the wire JSON
    strings so the UI doesn't re-parse per row.
    """

    id: int
    conversation_id: str
    user_id: str
    project_id: str
    prompt_request_id: str = ""
    role: str
    kind: str
    content: str = ""
    payload: dict[str, Any] | None = None
    attachments: list[Any] | None = None
    seq: int
    turn_seq: int
    created_at: int = Field(0, description="Unix epoch seconds")


class ConversationMessagesResponse(BaseModel):
    """One window of a conversation, and what the window hides.

    Every counter the servicer computes is declared here: pydantic drops what
    a model does not name, silently, and the whole point of these four is to
    stop a reader mistaking the edge of a window for the start of a
    conversation.
    """

    messages: list[ConversationMessageOut]
    #: Rows older than ``oldest_seq`` exist. False on a delta read, which says
    #: nothing about the head of the transcript.
    has_more_before: bool = False
    #: ``seq`` of the oldest row returned — the cursor to page back with.
    oldest_seq: int = 0
    #: The conversation's current maximum ``seq`` — the cursor to poll with,
    #: valid even when no rows came back.
    latest_seq: int = 0
    #: Rows the conversation has in total, regardless of this window.
    total_count: int = 0


class AppendConversationMessageBody(BaseModel):
    """One row to persist (written by the claude-bridge as the user)."""

    role: str
    kind: str
    content: str = ""
    payload: dict[str, Any] | None = None
    attachments: list[Any] | None = None
    prompt_request_id: str = ""
    turn_seq: int = 0


class AppendConversationMessagesBody(BaseModel):
    """A turn's worth of rows flushed in one round-trip."""

    messages: list[AppendConversationMessageBody]


class ShareEmailRequestBody(BaseModel):
    email: str


class ShareLinkResponseBody(BaseModel):
    token: str
    url: str
    conversation_id: str


class SharedConversationResponse(BaseModel):
    """Public read-only view of a link-shared snapshot (no auth)."""

    conversation: ConversationOut
    messages: list[ConversationMessageOut]


class CreateArtifactBody(BaseModel):
    """One agent-generated file to store (uploaded by the claude-bridge).

    ``content_b64`` is the base64-encoded raw bytes — mirrors how chat
    attachments already travel as base64, so the bridge's JSON HTTP client
    needs no multipart handling. The gateway caps the decoded size.
    """

    filename: str = Field(min_length=1, max_length=255)
    mime_type: str = ""
    content_b64: str = Field(min_length=1)
    # The assistant turn's per-conversation seq this artifact belongs to
    # (provenance); 0 when not yet known.
    message_seq: int = 0


class ArtifactOut(BaseModel):
    """Metadata for one stored artifact (UI-facing; no bytes).

    The bytes are fetched separately via the owner-authenticated download
    endpoint — they never ride in JSON listings.
    """

    id: str
    conversation_id: str
    filename: str
    mime_type: str = ""
    size_bytes: int = 0
    sha256: str = ""
    message_seq: int = 0
    created_at: int = Field(0, description="Unix epoch seconds")


class ArtifactListResponse(BaseModel):
    artifacts: list[ArtifactOut]
