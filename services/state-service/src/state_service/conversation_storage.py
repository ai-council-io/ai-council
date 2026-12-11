"""An AI-chat conversation on the store: its row, the listing, the public share token, the fork that
refuses a turn in flight, and the artifacts the agent leaves (ADR-043).
"""

from __future__ import annotations

import hashlib
import logging
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    Conversation,
    ConversationArtifact,
    ConversationMessage,
)
from state_service.row_company import _company_of_project, _project_company_column

logger = logging.getLogger(__name__)


# Conversation-message kinds that close a turn. A conversation is "stable"
# iff its newest row is one of these (or there are no rows at all). Used by
# ``fork_conversation`` to refuse mid-turn snapshots — claude-bridge persists
# the assistant side in a single batch on ``turn_complete``, so a snapshot
# taken before that batch lands would miss the assistant reply that the user
# already sees on screen via the WebSocket stream.
_TERMINAL_CONVERSATION_KINDS: frozenset[str] = frozenset({"turn_complete", "error"})


class ConversationTurnInFlightError(Exception):
    """Raised when fork_conversation is called mid-turn.

    The source conversation has a row newer than the last ``turn_complete`` /
    ``error`` row, i.e. claude-bridge has not yet flushed the in-flight
    assistant batch. Snapshotting now would drop that batch from the copy.
    The caller (servicer → api-gateway) is expected to map this to a
    ``FAILED_PRECONDITION`` / ``409 Conflict`` so the UI can ask the user to
    wait for the response to finish.
    """


class ConversationStorage:
    """The conversations and conversation_artifacts rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def create_conversation(
        self,
        *,
        user_id: str,
        project_id: str,
        title: str = "",
    ) -> Conversation:
        """Create a new live conversation owned by ``user_id``, under its project's company."""
        async with self._session_factory() as session:
            row = Conversation(
                user_id=user_id,
                project_id=project_id,
                title=title or "New chat",
                company_id=await _company_of_project(session, project_id),
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return row

    async def get_conversation(
        self,
        *,
        conversation_id: str,
        user_id: str | None = None,
    ) -> Conversation | None:
        """Fetch one conversation, optionally scoped to ``user_id``.

        ``user_id=None`` bypasses the ownership filter — reserved for the
        public-token read path, which has no authenticated user.
        """
        async with self._session_factory() as session:
            stmt = select(Conversation).where(Conversation.id == conversation_id)
            if user_id is not None:
                stmt = stmt.where(Conversation.user_id == user_id)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def list_conversations(
        self,
        *,
        user_id: str,
        project_id: str,
        limit: int = 200,
    ) -> list[Conversation]:
        """List a user's live conversations for a project, newest-updated first.

        Snapshots (``is_snapshot=True``) are excluded — they are share
        artifacts, not chats the user works in.
        """
        async with self._session_factory() as session:
            stmt = (
                select(Conversation)
                .where(Conversation.user_id == user_id)
                .where(Conversation.project_id == project_id)
                .where(Conversation.is_snapshot.is_(False))
                .order_by(Conversation.updated_at.desc())
                .limit(limit)
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def update_conversation(
        self,
        *,
        conversation_id: str,
        user_id: str,
        title: str,
    ) -> Conversation | None:
        """Rename a conversation. None on unknown id / owner mismatch."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .where(Conversation.user_id == user_id),
            )
            row = result.scalar_one_or_none()
            if row is None:
                return None
            row.title = title
            await session.commit()
            await session.refresh(row)
        return row

    async def delete_conversation(
        self,
        *,
        conversation_id: str,
        user_id: str,
    ) -> bool:
        """Delete a conversation (CASCADE drops its messages). Owner-scoped."""
        async with self._session_factory() as session:
            result = await session.execute(
                delete(Conversation)
                .where(Conversation.id == conversation_id)
                .where(Conversation.user_id == user_id),
            )
            await session.commit()
        # DELETE returns a CursorResult; pyright narrows to the base Result
        # which lacks ``rowcount`` (matches other usages in this file).
        return result.rowcount > 0  # type: ignore[attr-defined]

    async def get_conversation_by_public_token(
        self,
        public_token: str,
    ) -> Conversation | None:
        """Fetch a snapshot conversation by its public link token."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Conversation)
                .where(Conversation.public_token == public_token)
                .where(Conversation.is_snapshot.is_(True)),
            )
            return result.scalar_one_or_none()

    async def fork_conversation(
        self,
        *,
        source_conversation_id: str,
        target_user_id: str,
        actor_user_id: str,
        as_snapshot: bool = False,
        public_token: str | None = None,
        title: str | None = None,
    ) -> Conversation | None:
        """Deep-copy a conversation + all its messages into a new one.

        Single transaction. The new conversation is owned by
        ``target_user_id`` with provenance pointing at the source +
        ``actor_user_id``. ``as_snapshot`` + ``public_token`` mint a frozen
        read-only link-share copy. Returns ``None`` if the source is missing.

        Messages are copied verbatim with their ``seq`` / ``turn_seq``
        preserved (a faithful snapshot); ``conversation_id`` / ``user_id`` /
        ``project_id`` are rewritten to the new owner.
        """
        async with self._session_factory() as session:
            src_res = await session.execute(
                select(Conversation).where(
                    Conversation.id == source_conversation_id,
                ),
            )
            src = src_res.scalar_one_or_none()
            if src is None:
                return None

            # Refuse the fork while a turn is mid-flight. claude-bridge
            # writes the whole assistant side (tool rows + assistant_text +
            # turn_complete) in one batch at end-of-turn, so the newest row
            # being anything other than a terminal kind means the bridge has
            # not yet flushed and a snapshot taken now would silently miss
            # the response the user already sees streaming on screen.
            last_kind_res = await session.execute(
                select(ConversationMessage.kind)
                .where(
                    ConversationMessage.conversation_id == source_conversation_id,
                )
                .order_by(ConversationMessage.seq.desc())
                .limit(1),
            )
            last_kind = last_kind_res.scalar_one_or_none()
            if last_kind is not None and last_kind not in _TERMINAL_CONVERSATION_KINDS:
                raise ConversationTurnInFlightError(
                    "source conversation has an in-flight assistant turn",
                )

            new_id = str(uuid4())
            # A fork is written NOW, so it takes the project's company now — not the source's,
            # which may predate a move of the project (ADR-121).
            fork_company_id = await _company_of_project(session, src.project_id)
            new_conv = Conversation(
                id=new_id,
                user_id=target_user_id,
                project_id=src.project_id,
                title=title or src.title,
                is_snapshot=as_snapshot,
                public_token=public_token if as_snapshot else None,
                forked_from_conversation_id=src.id,
                forked_from_user_id=actor_user_id,
                company_id=fork_company_id,
            )
            session.add(new_conv)
            # Flush so the FK target exists before child inserts.
            await session.flush()

            msgs_res = await session.execute(
                select(ConversationMessage)
                .where(
                    ConversationMessage.conversation_id == source_conversation_id,
                )
                .order_by(ConversationMessage.seq.asc()),
            )
            for m in msgs_res.scalars().all():
                session.add(
                    ConversationMessage(
                        conversation_id=new_id,
                        user_id=target_user_id,
                        project_id=src.project_id,
                        company_id=fork_company_id,
                        prompt_request_id=m.prompt_request_id,
                        role=m.role,
                        kind=m.kind,
                        content=m.content,
                        payload=m.payload,
                        attachments=m.attachments,
                        seq=m.seq,
                        turn_seq=m.turn_seq,
                    ),
                )
            await session.commit()
            await session.refresh(new_conv)
        return new_conv

    async def create_conversation_artifact(
        self,
        *,
        conversation_id: str,
        filename: str,
        content: bytes,
        mime_type: str = "application/octet-stream",
        message_seq: int = 0,
    ) -> ConversationArtifact | None:
        """Store one agent-generated artifact under a conversation.

        Resolves ``user_id`` / ``project_id`` from the parent ``conversations``
        row (single source of truth for ownership), so the caller cannot spoof
        them; ``company_id`` is that project's company at this moment, not the
        conversation's — an artifact written after the project moved belongs to
        the company it was written under (ADR-121). Returns ``None`` if the
        conversation is missing — a benign no-op for the best-effort bridge
        harvester.

        ``sha256`` is computed here. ``(conversation_id, sha256)`` is UNIQUE:
        re-publishing byte-identical content returns the EXISTING row rather
        than raising, so the harvester is idempotent across retries.
        """
        sha = hashlib.sha256(content).hexdigest()
        async with self._session_factory() as session:
            conv_res = await session.execute(
                select(
                    Conversation.project_id,
                    Conversation.user_id,
                    _project_company_column(Conversation.project_id),
                ).where(Conversation.id == conversation_id),
            )
            conv = conv_res.one_or_none()
            if conv is None:
                logger.warning(
                    "create_conversation_artifact: conversation %s missing — "
                    "skipping (filename=%s)",
                    conversation_id, filename,
                )
                return None
            project_id, user_id, company_id = conv
            row = ConversationArtifact(
                conversation_id=conversation_id,
                user_id=user_id,
                project_id=project_id,
                company_id=company_id,
                message_seq=message_seq,
                filename=filename,
                mime_type=mime_type or "application/octet-stream",
                size_bytes=len(content),
                sha256=sha,
                content=content,
            )
            session.add(row)
            try:
                await session.commit()
            except IntegrityError:
                # Byte-identical content already stored for this conversation
                # (unique (conversation_id, sha256)) — return the existing row.
                await session.rollback()
                existing = await session.execute(
                    select(ConversationArtifact)
                    .where(ConversationArtifact.conversation_id == conversation_id)
                    .where(ConversationArtifact.sha256 == sha),
                )
                return existing.scalar_one_or_none()
            await session.refresh(row)
        return row

    async def get_conversation_artifact(
        self,
        *,
        artifact_id: str,
        conversation_id: str,
    ) -> ConversationArtifact | None:
        """Fetch one artifact WITH its bytes, scoped to a conversation.

        ``None`` on unknown id or a conversation mismatch — the gateway maps
        both to a 404 (existence hiding), so an attacker cannot tell an id
        that exists-but-isn't-here from one that doesn't exist.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ConversationArtifact)
                .where(ConversationArtifact.id == artifact_id)
                .where(ConversationArtifact.conversation_id == conversation_id),
            )
            return result.scalar_one_or_none()

    async def list_conversation_artifacts(
        self,
        *,
        conversation_id: str,
    ) -> list[ConversationArtifact]:
        """List a conversation's artifacts (metadata only), newest first.

        ``content`` is deferred-loaded by SQLAlchemy regardless; callers that
        only need metadata simply ignore it (the gateway list endpoint does).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ConversationArtifact)
                .where(ConversationArtifact.conversation_id == conversation_id)
                .order_by(ConversationArtifact.created_at.desc()),
            )
            return list(result.scalars().all())
