"""An AI-chat conversation's messages on the store: the appends and the windowed read of the
transcript (ADR-043).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    Conversation,
    ConversationMessage,
)
from state_service.row_company import _project_company_column
from state_service.stored_text import _strip_nul_json, _strip_nul_text

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConversationTranscriptPage:
    """One read of an AI-chat conversation, plus what the window hides.

    The sibling of :class:`ChatTranscriptPage`, and it exists for the same
    reason, learned twice: a bare list of rows cannot tell its reader whether
    it holds the whole transcript or a tail of it. On the AI chat the tail was
    1 000 rows, and past that the head of a conversation stopped being
    rendered with nothing saying so — measured in production on 2026-10-21,
    ``knowledge/note/6c4971f1192541d3b1beaa61bc21805e``.

    The cursor here is ``seq``, not a ``change_seq``: conversation rows are
    append-only, so a row never moves after it lands.
    """

    messages: list[ConversationMessage]
    #: Rows older than ``oldest_seq`` exist. Always False for a delta read,
    #: which says nothing about the head of the transcript.
    has_more_before: bool
    #: ``seq`` of the oldest row in ``messages``; 0 when there are none.
    oldest_seq: int
    #: The conversation's current maximum ``seq`` — the cursor to poll with
    #: next, valid even when ``messages`` is empty.
    latest_seq: int
    #: Rows the conversation has in total, regardless of this window.
    total_count: int


class ConversationMessageStorage:
    """The conversation_messages rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def append_conversation_message(
        self,
        *,
        conversation_id: str,
        user_id: str,
        role: str,
        kind: str,
        content: str | None = None,
        payload: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
        prompt_request_id: str | None = None,
        turn_seq: int = 0,
    ) -> ConversationMessage | None:
        """Append one conversation message row.

        Resolves ``project_id`` and validates ownership from the parent
        ``conversations`` row (locked ``FOR UPDATE`` so concurrent appenders
        serialise on per-conversation ``seq``). Returns ``None`` on unknown
        conversation or owner mismatch — a benign no-op for best-effort
        callers (the bridge). Bumps the parent's ``updated_at`` so the chat
        rises to the top of the history list.

        Idempotency: ``user_message`` / ``turn_complete`` are deduped on
        ``(conversation_id, prompt_request_id, kind, turn_seq)``.
        """
        # Storage invariant: text/jsonb columns cannot hold U+0000. Strip it
        # here (the single write boundary) so a tool result that inlined binary
        # (e.g. a screenshot's bytes) can never wedge persistence.
        content = _strip_nul_text(content)
        payload = _strip_nul_json(payload)
        attachments = _strip_nul_json(attachments)
        async with self._session_factory() as session:
            conv_row = await session.execute(
                select(
                    Conversation.id,
                    Conversation.project_id,
                    Conversation.user_id,
                    _project_company_column(Conversation.project_id),
                )
                .where(Conversation.id == conversation_id)
                .with_for_update(of=Conversation),
            )
            conv_match = conv_row.one_or_none()
            if conv_match is None:
                logger.warning(
                    "append_conversation_message: conversation %s missing — "
                    "skipping (kind=%s)",
                    conversation_id, kind,
                )
                return None
            _conv_id, project_id, conv_user_id, project_company_id = conv_match
            if conv_user_id != user_id:
                logger.warning(
                    "append_conversation_message: user_id mismatch for "
                    "conversation %s (supplied=%s, owner=%s) — skipping",
                    conversation_id, user_id, conv_user_id,
                )
                return None

            # Idempotency for at-least-once persistence: a retried row collapses
            # to the one already stored, keyed on its stable within-turn identity
            # (conversation_id, prompt_request_id, kind, turn_seq). Dedupe ALL
            # kinds — not just user_message/turn_complete — so a re-sent
            # assistant_text / tool_start / error never double-inserts. Race-free
            # under the FOR UPDATE lock above; the partial unique index
            # (migration 031) is the DB-level backstop.
            if prompt_request_id:
                existing = await session.execute(
                    select(ConversationMessage)
                    .where(ConversationMessage.conversation_id == conversation_id)
                    .where(ConversationMessage.prompt_request_id == prompt_request_id)
                    .where(ConversationMessage.kind == kind)
                    .where(ConversationMessage.turn_seq == turn_seq),
                )
                row = existing.scalar_one_or_none()
                if row is not None:
                    return row

            max_seq = await session.execute(
                select(func.coalesce(func.max(ConversationMessage.seq), 0))
                .where(ConversationMessage.conversation_id == conversation_id),
            )
            next_seq = int(max_seq.scalar_one()) + 1

            row = ConversationMessage(
                conversation_id=conversation_id,
                user_id=user_id,
                project_id=project_id,
                company_id=project_company_id,
                prompt_request_id=prompt_request_id,
                role=role,
                kind=kind,
                content=content,
                payload=payload,
                attachments=attachments,
                seq=next_seq,
                turn_seq=turn_seq,
            )
            session.add(row)
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id)
                .values(updated_at=func.now()),
            )
            await session.commit()
            await session.refresh(row)
        return row

    async def append_conversation_messages(
        self,
        *,
        conversation_id: str,
        user_id: str,
        messages: list[dict[str, Any]],
    ) -> list[ConversationMessage]:
        """Append several rows in one transaction (turn-end flush).

        All rows share the parent ``conversation_id`` / ``user_id``. Locks
        the conversation once, assigns contiguous ``seq`` values, dedupes
        idempotent kinds individually. Returns the persisted rows, or an
        empty list on unknown conversation / owner mismatch.
        """
        if not messages:
            return []
        async with self._session_factory() as session:
            conv_row = await session.execute(
                select(
                    Conversation.id,
                    Conversation.project_id,
                    Conversation.user_id,
                    _project_company_column(Conversation.project_id),
                )
                .where(Conversation.id == conversation_id)
                .with_for_update(of=Conversation),
            )
            conv_match = conv_row.one_or_none()
            if conv_match is None or conv_match[2] != user_id:
                logger.warning(
                    "append_conversation_messages: conversation %s missing or "
                    "owner mismatch — skipping %d row(s)",
                    conversation_id, len(messages),
                )
                return []
            _conv_id, project_id, _owner, project_company_id = conv_match

            max_seq_res = await session.execute(
                select(func.coalesce(func.max(ConversationMessage.seq), 0))
                .where(ConversationMessage.conversation_id == conversation_id),
            )
            next_seq = int(max_seq_res.scalar_one())

            persisted: list[ConversationMessage] = []
            for spec in messages:
                kind = spec["kind"]
                prompt_request_id = spec.get("prompt_request_id")
                turn_seq = int(spec.get("turn_seq", 0))
                # Dedupe ALL kinds on the stable (conv, prompt_request_id, kind,
                # turn_seq) identity — see append_conversation_message.
                if prompt_request_id:
                    existing = await session.execute(
                        select(ConversationMessage)
                        .where(ConversationMessage.conversation_id == conversation_id)
                        .where(
                            ConversationMessage.prompt_request_id == prompt_request_id,
                        )
                        .where(ConversationMessage.kind == kind)
                        .where(ConversationMessage.turn_seq == turn_seq),
                    )
                    dupe = existing.scalar_one_or_none()
                    if dupe is not None:
                        persisted.append(dupe)
                        continue
                next_seq += 1
                # Storage invariant: strip U+0000 (text/jsonb cannot hold it).
                row = ConversationMessage(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    project_id=project_id,
                    company_id=project_company_id,
                    prompt_request_id=prompt_request_id,
                    role=spec["role"],
                    kind=kind,
                    content=_strip_nul_text(spec.get("content")),
                    payload=_strip_nul_json(spec.get("payload")),
                    attachments=_strip_nul_json(spec.get("attachments")),
                    seq=next_seq,
                    turn_seq=turn_seq,
                )
                session.add(row)
                persisted.append(row)
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id)
                .values(updated_at=func.now()),
            )
            await session.commit()
            for row in persisted:
                await session.refresh(row)
        return persisted

    async def list_conversation_messages(
        self,
        *,
        conversation_id: str,
        user_id: str | None = None,
        limit: int = 1000,
        before_seq: int = 0,
        since_seq: int = 0,
    ) -> ConversationTranscriptPage:
        """Read a conversation's transcript in one of three shapes; see the proto.

        ``user_id=None`` bypasses the ownership filter (public-token path);
        otherwise it is a defence-in-depth filter on top of the gateway's
        ownership check.

        * **tail** (no cursor) — the newest ``limit`` rows, oldest first so
          the UI renders without a reverse pass.
        * **page back** (``before_seq``) — the ``limit`` rows immediately
          older than that seq, same order. Paging back from the tail
          reconstructs the whole transcript with no gaps and no repeats.
        * **delta** (``since_seq``) — every row newer than the cursor. Rows
          are append-only here (nothing updates or deletes one), so ``seq``
          is a sound delta cursor and the rows arrive in ``seq`` order like
          the other two shapes. The task transcript needs a ``change_seq``
          because its terminal row is superseded in place; this one does not.

        The counters are computed for every shape, including when no rows
        come back: an idle delta poll still has to advance its cursor, and
        the reader still has to be able to tell the start of a conversation
        from the edge of a window.
        """
        if before_seq > 0 and since_seq > 0:
            # Not a precedence rule: a caller that asked two questions cannot
            # know which answer it is being handed.
            msg = "before_seq and since_seq are mutually exclusive"
            raise ValueError(msg)
        async with self._session_factory() as session:
            scoped = select(ConversationMessage).where(
                ConversationMessage.conversation_id == conversation_id,
            )
            if user_id is not None:
                scoped = scoped.where(ConversationMessage.user_id == user_id)
            if since_seq > 0:
                # No ``limit``: the delta is what arrived since the caller
                # last looked, and silently truncating it would leave them
                # believing they are current when they are not.
                stmt = scoped.where(ConversationMessage.seq > since_seq).order_by(
                    ConversationMessage.seq,
                )
                rows = list((await session.execute(stmt)).scalars().all())
            else:
                stmt = scoped
                if before_seq > 0:
                    stmt = stmt.where(ConversationMessage.seq < before_seq)
                stmt = stmt.order_by(ConversationMessage.seq.desc()).limit(limit)
                rows = list((await session.execute(stmt)).scalars().all())
                rows.reverse()

            totals_stmt = select(
                func.count(),
                func.coalesce(func.max(ConversationMessage.seq), 0),
                func.coalesce(func.min(ConversationMessage.seq), 0),
            ).where(ConversationMessage.conversation_id == conversation_id)
            if user_id is not None:
                totals_stmt = totals_stmt.where(ConversationMessage.user_id == user_id)
            total_count, latest_seq, first_seq = (
                await session.execute(totals_stmt)
            ).one()

        oldest_seq = min((r.seq for r in rows), default=0)
        # Only the windowed shapes can speak about the head of the transcript.
        # A delta says nothing about it — its rows are whatever arrived — so
        # it never claims there is more before.
        has_more_before = (
            since_seq <= 0 and bool(rows) and oldest_seq > int(first_seq)
        )
        return ConversationTranscriptPage(
            messages=rows,
            has_more_before=has_more_before,
            oldest_seq=oldest_seq,
            latest_seq=int(latest_seq),
            total_count=int(total_count),
        )
