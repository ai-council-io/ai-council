"""AI Chat conversation REST endpoints (migration 025).

Thin proxy surface for the persistent, shareable AI Chat:

* ``POST   /api/v1/conversations``                 — create a conversation.
* ``GET    /api/v1/conversations?project_id=``     — list the user's chats.
* ``GET    /api/v1/conversations/{id}``            — one conversation.
* ``PATCH  /api/v1/conversations/{id}``            — rename.
* ``DELETE /api/v1/conversations/{id}``            — delete (+ its messages).
* ``GET    /api/v1/conversations/{id}/messages``   — transcript.
* ``POST   /api/v1/conversations/{id}/messages``   — append one row.
* ``POST   /api/v1/conversations/{id}/messages/batch`` — append a turn.
* ``POST   /api/v1/conversations/{id}/share/email`` — fork into a user's list.
* ``POST   /api/v1/conversations/{id}/share/link``  — mint a public snapshot.
* ``GET    /api/v1/shared/{token}``                — PUBLIC read-only view.
* ``POST   /api/v1/shared/{token}/import``         — fork a snapshot to caller.

Business logic (ownership, fork transaction, snapshot) lives in
state-service; this file only converts REST ↔ gRPC and plumbs the
authenticated user id. ``GET /api/v1/shared/{token}`` is the one
unauthenticated route (allow-listed in ``middleware/auth.py``); every
other endpoint is owner-gated.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import secrets
from collections.abc import Iterable
from typing import Any

from ai_council_proto.ai_council.state.v1 import (
    AppendConversationMessageRequest as ProtoAppendConversationMessage,
)
from ai_council_proto.ai_council.state.v1 import (
    AppendConversationMessagesRequest as ProtoAppendConversationMessages,
)
from ai_council_proto.ai_council.state.v1 import (
    BatchGetUsersRequest as ProtoBatchGetUsers,
)
from ai_council_proto.ai_council.state.v1 import (
    ConversationArtifact as ProtoConversationArtifact,
)
from ai_council_proto.ai_council.state.v1 import (
    ConversationMessage as ProtoConversationMessage,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateConversationArtifactRequest as ProtoCreateConversationArtifact,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateConversationRequest as ProtoCreateConversation,
)
from ai_council_proto.ai_council.state.v1 import (
    DeleteConversationRequest as ProtoDeleteConversation,
)
from ai_council_proto.ai_council.state.v1 import (
    ForkConversationRequest as ProtoForkConversation,
)
from ai_council_proto.ai_council.state.v1 import (
    GetConversationArtifactRequest as ProtoGetConversationArtifact,
)
from ai_council_proto.ai_council.state.v1 import (
    GetConversationByPublicTokenRequest as ProtoGetConversationByPublicToken,
)
from ai_council_proto.ai_council.state.v1 import (
    GetConversationRequest as ProtoGetConversation,
)
from ai_council_proto.ai_council.state.v1 import (
    GetUserByEmailRequest as ProtoGetUserByEmail,
)
from ai_council_proto.ai_council.state.v1 import (
    ListConversationArtifactsRequest as ProtoListConversationArtifacts,
)
from ai_council_proto.ai_council.state.v1 import (
    ListConversationMessagesRequest as ProtoListConversationMessages,
)
from ai_council_proto.ai_council.state.v1 import (
    ListConversationsRequest as ProtoListConversations,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateConversationRequest as ProtoUpdateConversation,
)
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.content_disposition import content_disposition
from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.conversations import (
    AppendConversationMessageBody,
    AppendConversationMessagesBody,
    ArtifactListResponse,
    ArtifactOut,
    ConversationListResponse,
    ConversationMessageOut,
    ConversationMessagesResponse,
    ConversationOut,
    CreateArtifactBody,
    CreateConversationRequestBody,
    DeleteConversationResponseBody,
    SharedConversationResponse,
    ShareEmailRequestBody,
    ShareLinkResponseBody,
    UpdateConversationRequestBody,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["conversations"])

# Decoded-size ceiling for a single agent-generated artifact. Mirrors the
# workspace attachment cap (routes/tasks.py); articles/analyses are text and
# sit far below this — the cap is an anti-DoS guard on the blob column.
_ARTIFACT_MAX_BYTES = 25 * 1024 * 1024

# Conservative whitelist for the Content-Disposition filename (mirrors
# routes/export.py): strip anything unsafe in HTTP headers / cross-OS
# filesystems. The real bytes carry the content; the name is cosmetic.
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_attachment_filename(filename: str) -> str:
    """Sanitise an agent-chosen filename for a download's Content-Disposition.

    Drops any directory part, collapses unsafe runs to ``-``, strips leading
    dots (no hidden/`..` names), and falls back to ``download`` when nothing
    usable remains.
    """
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    safe = _FILENAME_SAFE_RE.sub("-", base).strip(".-")
    return safe or "download"


# ---------------------------------------------------------------------------
# Helpers (per-file, matching the established route-module pattern)
# ---------------------------------------------------------------------------


def _require_user(request: Request) -> str:
    """Fetch ``request.state.user_id`` or raise 401."""
    user_id = getattr(request.state, "user_id", None)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user required",
        )
    return user_id


def _translate_grpc_error(exc: GRPCError) -> HTTPException:
    """Map a gRPC status to HTTP using the gateway's ONE status table.

    This used to be a second, hand-written table covering four statuses and sending
    everything else to ``500``. Two of the statuses it did not name are caller-fixable —
    ``ALREADY_EXISTS`` and ``PERMISSION_DENIED`` — so a user who could have resolved the
    problem in seconds was told the server was broken and invited to retry. That is the
    exact failure the `a-caller-fault-grpc-status-never-falls-through-to-500` MUST
    describes, and a duplicated table is how it survives: both copies look plausible and
    only one stays right.

    ``detail`` stays a plain STRING here rather than the structured
    ``{"error", "message"}`` body, because that string is a contract with the UI —
    ``ShareDialog.tsx`` renders ``resp.data.detail`` verbatim in a toast on 409. See
    :func:`api_gateway.grpc_errors.grpc_error_to_http_text`.
    """
    return grpc_error_to_http_text(exc)


def _ts(stamp: Any) -> int:  # noqa: ANN401 — betterproto Timestamp dataclass
    """Project a betterproto Timestamp to epoch seconds (0 when absent)."""
    if stamp and stamp.seconds:
        return int(stamp.seconds)
    return 0


def _conversation_to_schema(
    c: Any,  # noqa: ANN401 — betterproto Conversation dataclass
    *,
    shared_by_email: str = "",
) -> ConversationOut:
    """Decode a wire ``Conversation`` into the UI-facing schema."""
    return ConversationOut(
        id=c.id,
        user_id=c.user_id,
        project_id=c.project_id,
        title=c.title,
        is_snapshot=c.is_snapshot,
        public_token=c.public_token,
        forked_from_conversation_id=c.forked_from_conversation_id,
        forked_from_user_id=c.forked_from_user_id,
        shared_by_email=shared_by_email,
        created_at=_ts(c.created_at),
        updated_at=_ts(c.updated_at),
    )


def _conversation_message_to_schema(
    m: Any,  # noqa: ANN401 — betterproto ConversationMessage dataclass
) -> ConversationMessageOut:
    """Decode a wire ``ConversationMessage`` into the UI-facing schema."""
    payload: dict[str, Any] | None = None
    if m.payload_json:
        try:
            decoded = json.loads(m.payload_json)
            if isinstance(decoded, dict):
                payload = decoded
        except json.JSONDecodeError:
            logger.warning("conversation msg %s: malformed payload_json", m.id)
    attachments: list[Any] | None = None
    if m.attachments_json:
        try:
            decoded_att = json.loads(m.attachments_json)
            if isinstance(decoded_att, list):
                attachments = decoded_att
        except json.JSONDecodeError:
            logger.warning("conversation msg %s: malformed attachments_json", m.id)
    return ConversationMessageOut(
        id=m.id,
        conversation_id=m.conversation_id,
        user_id=m.user_id,
        project_id=m.project_id,
        prompt_request_id=m.prompt_request_id,
        role=m.role,
        kind=m.kind,
        content=m.content,
        payload=payload,
        attachments=attachments,
        seq=m.seq,
        turn_seq=m.turn_seq,
        created_at=_ts(m.created_at),
    )


async def _require_conversation_ownership(
    request: Request, conversation_id: str,
) -> tuple[str, Any]:  # noqa: ANN401 — second slot is betterproto Conversation
    """Verify the caller owns ``conversation_id``; return ``(user_id, conv)``.

    Missing row and non-owner both surface as 404 (non-disclosure), matching
    the workspace task-ownership gate.
    """
    user_id = _require_user(request)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_conversation(
            ProtoGetConversation(conversation_id=conversation_id, user_id=user_id),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    return user_id, resp.conversation


# The AI Chat's grants (ADR-120): reading a conversation is ``chat:view``, changing anything —
# a new conversation, a row, a name, a share, an import — is ``chat:edit``. Independent grants:
# a write never needs view. The denial names the grant, so a person told "no" knows what to ask
# an administrator for.
_CHAT = "chat"
_DENIED = {
    "view": "Reading this project's AI Chat needs the AI Chat · View permission",
    "edit": "Writing in this project's AI Chat needs the AI Chat · Edit permission",
}


async def _own_conversation(
    request: Request, conversation_id: str, *, write: bool,
) -> tuple[str, Any]:  # noqa: ANN401 — second slot is betterproto Conversation
    """The caller's conversation, once they may read — or, with ``write``, change — it.

    Ownership first, so a conversation that is not the caller's is a 404 rather than a 403
    that confirms it exists; then the grant, on the project the STORED conversation belongs
    to — never on one the request names.
    """
    user_id, conv = await _require_conversation_ownership(request, conversation_id)
    action = "edit" if write else "view"
    await enforce_project_permission(
        request, conv.project_id, feature=_CHAT, action=action, denial_detail=_DENIED[action],
    )
    return user_id, conv


# The one row that OPENS a turn — the person's own words. Writing those is `chat:edit`.
_OPENS_A_TURN = "user_message"


async def _may_append(
    request: Request, conversation_id: str, kinds: Iterable[str],
) -> str:
    """The caller's id, once they may add rows of ``kinds`` to their conversation.

    A turn is authorised ONCE, by the claude-bridge, when it starts (``chat:edit``, asked per
    turn). Everything the turn writes after its opening row — the answer as it streams, a
    question and the person's answer to it, the terminal row — is that turn's continuation, and
    needs only ownership: refusing it because a grant was withdrawn mid-turn would cut the turn's
    history short of its terminal row, a conversation left open forever (ADR-043 I3). The opening
    row is the person's own words; writing those, through the bridge or any other door, is what
    ``chat:edit`` is.
    """
    if _OPENS_A_TURN in kinds:
        user_id, _conv = await _own_conversation(request, conversation_id, write=True)
    else:
        user_id, _conv = await _require_conversation_ownership(request, conversation_id)
    return user_id


async def _resolve_sharer_emails(
    grpc_pool: Any,  # noqa: ANN401 — dynamically-typed gRPC client pool
    conversations: list[Any],
) -> dict[str, str]:
    """Resolve ``forked_from_user_id`` → email for the "shared by" badge."""
    ids = sorted({c.forked_from_user_id for c in conversations if c.forked_from_user_id})
    if not ids:
        return {}
    try:
        resp = await grpc_pool.state.batch_get_users(ProtoBatchGetUsers(ids=ids))
    except GRPCError:
        logger.warning("conversation list: failed to resolve sharer emails")
        return {}
    return {u.id: u.email for u in resp.users}


# ---------------------------------------------------------------------------
# Conversation CRUD
# ---------------------------------------------------------------------------


@router.post(
    "/conversations",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation(
    request: Request, body: CreateConversationRequestBody,
) -> ConversationOut:
    """Create a new live conversation owned by the caller."""
    user_id = _require_user(request)
    if not body.project_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="project_id is required",
        )
    await enforce_project_permission(
        request, body.project_id, feature=_CHAT, action="edit", denial_detail=_DENIED["edit"],
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.create_conversation(
            ProtoCreateConversation(
                user_id=user_id,
                project_id=body.project_id,
                title=body.title or "",
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return _conversation_to_schema(resp.conversation)


@router.get("/conversations", response_model=ConversationListResponse)
async def list_conversations(
    request: Request,
    project_id: str = Query(...),
    limit: int = Query(default=200, ge=1, le=500),
) -> ConversationListResponse:
    """List the caller's live conversations for a project (newest first)."""
    user_id = _require_user(request)
    await enforce_project_permission(
        request, project_id, feature=_CHAT, action="view", denial_detail=_DENIED["view"],
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_conversations(
            ProtoListConversations(
                user_id=user_id, project_id=project_id, limit=limit,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    email_map = await _resolve_sharer_emails(grpc_pool, resp.conversations)
    return ConversationListResponse(
        conversations=[
            _conversation_to_schema(
                c, shared_by_email=email_map.get(c.forked_from_user_id, ""),
            )
            for c in resp.conversations
        ],
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
async def get_conversation(
    request: Request, conversation_id: str,
) -> ConversationOut:
    """Fetch one conversation the caller owns (404 otherwise)."""
    _user_id, conv = await _own_conversation(request, conversation_id, write=False)
    grpc_pool = request.app.state.grpc_pool
    shared_by = ""
    if conv.forked_from_user_id:
        email_map = await _resolve_sharer_emails(grpc_pool, [conv])
        shared_by = email_map.get(conv.forked_from_user_id, "")
    return _conversation_to_schema(conv, shared_by_email=shared_by)


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    request: Request, conversation_id: str, body: UpdateConversationRequestBody,
) -> ConversationOut:
    """Rename a conversation the caller owns."""
    user_id, _conv = await _own_conversation(request, conversation_id, write=True)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.update_conversation(
            ProtoUpdateConversation(
                conversation_id=conversation_id,
                user_id=user_id,
                title=body.title,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    return _conversation_to_schema(resp.conversation)


@router.delete(
    "/conversations/{conversation_id}",
    response_model=DeleteConversationResponseBody,
)
async def delete_conversation(
    request: Request, conversation_id: str,
) -> DeleteConversationResponseBody:
    """Delete a conversation (and its messages) the caller owns."""
    user_id, _conv = await _own_conversation(request, conversation_id, write=True)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.delete_conversation(
            ProtoDeleteConversation(
                conversation_id=conversation_id, user_id=user_id,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    if not resp.deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found",
        )
    return DeleteConversationResponseBody(deleted=True)


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationMessagesResponse,
)
async def list_conversation_messages(
    request: Request,
    conversation_id: str,
    limit: int = Query(default=1000, ge=1, le=5000),
    before_seq: int = Query(default=0, ge=0),
    since_seq: int = Query(default=0, ge=0),
) -> ConversationMessagesResponse:
    """Return a window of the transcript for a conversation the caller owns.

    Three shapes, chosen by the cursors (mutually exclusive, see the proto):
    no cursor is the tail, ``before_seq`` pages back, ``since_seq`` is the
    delta a poll asks for.
    """
    user_id, _conv = await _own_conversation(request, conversation_id, write=False)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_conversation_messages(
            ProtoListConversationMessages(
                conversation_id=conversation_id,
                user_id=user_id,
                limit=limit,
                before_seq=before_seq,
                since_seq=since_seq,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return ConversationMessagesResponse(
        messages=[_conversation_message_to_schema(m) for m in resp.messages],
        has_more_before=resp.has_more_before,
        oldest_seq=resp.oldest_seq,
        latest_seq=resp.latest_seq,
        total_count=resp.total_count,
    )


def _body_to_proto_message(
    conversation_id: str, user_id: str, body: AppendConversationMessageBody,
) -> ProtoConversationMessage:
    """Build a wire ``ConversationMessage`` from a REST append body."""
    return ProtoConversationMessage(
        conversation_id=conversation_id,
        user_id=user_id,
        role=body.role,
        kind=body.kind,
        content=body.content or "",
        payload_json=json.dumps(body.payload) if body.payload is not None else "",
        attachments_json=(
            json.dumps(body.attachments) if body.attachments is not None else ""
        ),
        prompt_request_id=body.prompt_request_id or "",
        turn_seq=body.turn_seq,
    )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationMessageOut,
    status_code=status.HTTP_201_CREATED,
)
async def append_conversation_message(
    request: Request, conversation_id: str, body: AppendConversationMessageBody,
) -> ConversationMessageOut:
    """Append one row (written by the claude-bridge as the user).

    The conversation is read first: ownership, and — for the row that opens a turn — the grant
    (``chat:edit``) on its project, which only the stored row knows (:func:`_may_append`). The
    bridge writes through a durable outbox off the turn's critical path, so the read costs the
    person nothing they wait on.
    """
    user_id = await _may_append(request, conversation_id, (body.kind,))
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.append_conversation_message(
            ProtoAppendConversationMessage(
                message=_body_to_proto_message(conversation_id, user_id, body),
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    if not resp.message.conversation_id:
        # state-service no-op (unknown conversation / owner mismatch).
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found",
        )
    return _conversation_message_to_schema(resp.message)


@router.post(
    "/conversations/{conversation_id}/messages/batch",
    response_model=ConversationMessagesResponse,
    status_code=status.HTTP_201_CREATED,
)
async def append_conversation_messages_batch(
    request: Request, conversation_id: str, body: AppendConversationMessagesBody,
) -> ConversationMessagesResponse:
    """Append a turn's worth of rows in one round-trip (bridge turn-flush, :func:`_may_append`)."""
    user_id = await _may_append(request, conversation_id, [m.kind for m in body.messages])
    if not body.messages:
        return ConversationMessagesResponse(messages=[])
    grpc_pool = request.app.state.grpc_pool
    proto_msgs = [
        _body_to_proto_message(conversation_id, user_id, m) for m in body.messages
    ]
    try:
        resp = await grpc_pool.state.append_conversation_messages(
            ProtoAppendConversationMessages(messages=proto_msgs),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return ConversationMessagesResponse(
        messages=[_conversation_message_to_schema(m) for m in resp.messages],
    )


# ---------------------------------------------------------------------------
# Agent-generated artifacts (downloads) — migration 032
# ---------------------------------------------------------------------------


def _artifact_to_schema(
    a: Any,  # noqa: ANN401 — betterproto ConversationArtifact dataclass
) -> ArtifactOut:
    """Decode a wire ``ConversationArtifact`` into the UI-facing schema (no bytes)."""
    return ArtifactOut(
        id=a.id,
        conversation_id=a.conversation_id,
        filename=a.filename,
        mime_type=a.mime_type,
        size_bytes=a.size_bytes,
        sha256=a.sha256,
        message_seq=a.message_seq,
        created_at=_ts(a.created_at),
    )


@router.post(
    "/conversations/{conversation_id}/artifacts",
    response_model=ArtifactOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation_artifact(
    request: Request, conversation_id: str, body: CreateArtifactBody,
) -> ArtifactOut:
    """Store one agent-generated file (uploaded by the claude-bridge).

    Owner-gated: the bridge calls this with a freshly-minted token for the
    conversation's owner. state-service resolves ownership/tenancy from the
    parent conversation, so the body cannot spoof them.
    """
    _user_id, _conv = await _own_conversation(request, conversation_id, write=True)
    try:
        content = base64.b64decode(body.content_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="content_b64 must be valid base64",
        ) from exc
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="artifact is empty",
        )
    if len(content) > _ARTIFACT_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"artifact exceeds {_ARTIFACT_MAX_BYTES} bytes",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.create_conversation_artifact(
            ProtoCreateConversationArtifact(
                artifact=ProtoConversationArtifact(
                    conversation_id=conversation_id,
                    filename=body.filename,
                    mime_type=body.mime_type or "application/octet-stream",
                    content=content,
                    message_seq=body.message_seq,
                ),
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    if not resp.artifact.id:
        # state-service no-op (conversation vanished between gate and write).
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found",
        )
    return _artifact_to_schema(resp.artifact)


@router.get(
    "/conversations/{conversation_id}/artifacts",
    response_model=ArtifactListResponse,
)
async def list_conversation_artifacts(
    request: Request, conversation_id: str,
) -> ArtifactListResponse:
    """List a conversation's artifacts (metadata only). Owner-gated."""
    await _own_conversation(request, conversation_id, write=False)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_conversation_artifacts(
            ProtoListConversationArtifacts(conversation_id=conversation_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return ArtifactListResponse(
        artifacts=[_artifact_to_schema(a) for a in resp.artifacts],
    )


@router.get("/conversations/{conversation_id}/artifacts/{artifact_id}/download")
async def download_conversation_artifact(
    request: Request, conversation_id: str, artifact_id: str,
) -> Response:
    """Stream one artifact's bytes to the owner as a file download.

    Authenticated + owner-gated (no public/signed link): the UI fetches this
    with the session JWT and saves the resulting blob. A missing artifact or a
    conversation mismatch both surface as 404 (existence hiding).
    """
    await _own_conversation(request, conversation_id, write=False)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_conversation_artifact(
            ProtoGetConversationArtifact(
                artifact_id=artifact_id, conversation_id=conversation_id,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    art = resp.artifact
    filename = _safe_attachment_filename(art.filename)
    return Response(
        content=bytes(art.content),
        media_type=art.mime_type or "application/octet-stream",
        headers={"Content-Disposition": content_disposition(filename)},
    )


# ---------------------------------------------------------------------------
# Sharing
# ---------------------------------------------------------------------------


@router.post(
    "/conversations/{conversation_id}/share/email",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def share_conversation_by_email(
    request: Request, conversation_id: str, body: ShareEmailRequestBody,
) -> ConversationOut:
    """Fork this conversation into another user's history (snapshot in time)."""
    user_id, conv = await _own_conversation(request, conversation_id, write=True)
    email = (body.email or "").strip()
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="email is required",
        )
    grpc_pool = request.app.state.grpc_pool
    try:
        user_resp = await grpc_pool.state.get_user_by_email(
            ProtoGetUserByEmail(email=email),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    if not user_resp.found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No registered user with that email",
        )
    target_user_id = user_resp.user.id
    if target_user_id == user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot share a conversation with yourself",
        )
    try:
        fork_resp = await grpc_pool.state.fork_conversation(
            ProtoForkConversation(
                source_conversation_id=conversation_id,
                target_user_id=target_user_id,
                actor_user_id=user_id,
                as_snapshot=False,
                title=conv.title,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return _conversation_to_schema(fork_resp.conversation)


@router.post(
    "/conversations/{conversation_id}/share/link",
    response_model=ShareLinkResponseBody,
    status_code=status.HTTP_201_CREATED,
)
async def share_conversation_by_link(
    request: Request, conversation_id: str,
) -> ShareLinkResponseBody:
    """Mint a frozen read-only snapshot + public link for this conversation."""
    user_id, conv = await _own_conversation(request, conversation_id, write=True)
    grpc_pool = request.app.state.grpc_pool
    token = secrets.token_urlsafe(32)
    try:
        fork_resp = await grpc_pool.state.fork_conversation(
            ProtoForkConversation(
                source_conversation_id=conversation_id,
                target_user_id=user_id,
                actor_user_id=user_id,
                as_snapshot=True,
                public_token=token,
                title=conv.title,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    snap = fork_resp.conversation
    return ShareLinkResponseBody(
        token=snap.public_token,
        url=f"/shared/{snap.public_token}",
        conversation_id=snap.id,
    )


@router.get("/shared/{token}", response_model=SharedConversationResponse)
async def get_shared_conversation(
    request: Request, token: str,
) -> SharedConversationResponse:
    """PUBLIC read-only view of a link-shared snapshot (no auth).

    Allow-listed in ``middleware/auth.py`` — renders purely from stored
    text, so no project resolution or ownership is involved.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        conv_resp = await grpc_pool.state.get_conversation_by_public_token(
            ProtoGetConversationByPublicToken(public_token=token),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Shared conversation not found",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    conv = conv_resp.conversation
    try:
        msgs_resp = await grpc_pool.state.list_conversation_messages(
            ProtoListConversationMessages(
                conversation_id=conv.id, user_id="", limit=5000,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return SharedConversationResponse(
        conversation=_conversation_to_schema(conv),
        messages=[_conversation_message_to_schema(m) for m in msgs_resp.messages],
    )


@router.post(
    "/shared/{token}/import",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
)
async def import_shared_conversation(
    request: Request, token: str,
) -> ConversationOut:
    """Fork a public snapshot into an editable conversation the caller owns."""
    user_id = _require_user(request)
    grpc_pool = request.app.state.grpc_pool
    try:
        conv_resp = await grpc_pool.state.get_conversation_by_public_token(
            ProtoGetConversationByPublicToken(public_token=token),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Shared conversation not found",
            ) from exc
        raise _translate_grpc_error(exc) from exc
    snapshot = conv_resp.conversation
    # The copy lands in the snapshot's project, as a conversation the caller can write in.
    await enforce_project_permission(
        request, snapshot.project_id, feature=_CHAT, action="edit", denial_detail=_DENIED["edit"],
    )
    try:
        fork_resp = await grpc_pool.state.fork_conversation(
            ProtoForkConversation(
                source_conversation_id=snapshot.id,
                target_user_id=user_id,
                # Provenance points at whoever originally shared the snapshot.
                actor_user_id=snapshot.forked_from_user_id or snapshot.user_id,
                as_snapshot=False,
                title=snapshot.title,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return _conversation_to_schema(fork_resp.conversation)
