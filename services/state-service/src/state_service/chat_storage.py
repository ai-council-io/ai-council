"""A task's chat transcript on the store: the append that keeps one terminal row per turn, windowed
reads, a turn's rows and the token summary (ADR-043).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import (
    ChatMessage,
    Task,
)
from state_service.row_company import _project_company_column
from state_service.stored_text import _strip_nul_json, _strip_nul_text
from state_service.token_summary import TokenSummary, carry_spent_tokens, summarize

logger = logging.getLogger(__name__)


# Chat kinds that occupy a fixed position per turn — deduped on append
# so a writer retry doesn't double-insert the same row.  Streaming
# kinds (assistant_text segments, tool/permission/question events) are
# never deduped: each event is real.
_IDEMPOTENT_CHAT_KINDS: frozenset[str] = frozenset({"user_message", "turn_complete"})


# Chat kinds that END a turn.  At most ONE of these may exist per
# ``prompt_request_id``: the UI's completion oracle is "a terminal row exists"
# (ADR-043 I3), and a turn now has several legitimate producers that can race
# to declare it over — the agent's own turn_complete/error, agent-gateway's
# turn supervisor (budget expiry, agent disconnect), and the orchestrator (the
# dispatch never reached the agent).  Enforcing single-terminal here, where the
# rows live, means no producer has to know about the others.
_TERMINAL_CHAT_KINDS: frozenset[str] = frozenset({"turn_complete", "error"})


@dataclass(frozen=True)
class ChatTranscriptPage:
    """One read of a task's chat transcript, plus what the window hides.

    The counters are the point. A bare list of rows cannot tell a caller
    whether it holds the whole transcript or a tail of it — which is how a
    500-row window went unnoticed until a task grew to 684 rows and its
    opening messages simply stopped being rendered, with nothing anywhere
    saying so. Every read now carries how much exists and where this window
    sits inside it.
    """

    messages: list[ChatMessage]
    #: Rows older than ``oldest_seq`` exist. Always False for a delta read,
    #: which says nothing about the head of the transcript.
    has_more_before: bool
    #: ``seq`` of the oldest row in ``messages``; 0 when there are none.
    oldest_seq: int
    #: The task's current maximum ``change_seq`` — the cursor to poll with
    #: next, valid even when ``messages`` is empty.
    latest_change_seq: int
    #: Rows the task has in total, regardless of this window.
    total_count: int


class ChatStorage:
    """The chat_messages rows of a task, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def append_chat_message(
        self,
        *,
        task_id: str,
        user_id: str,
        role: str,
        kind: str,
        content: str | None = None,
        payload: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
        prompt_request_id: str | None = None,
        turn_seq: int = 0,
        session_id: str | None = None,
    ) -> ChatMessage | None:
        """Append one chat row.

        Resolves ``project_id`` and validates ownership server-side from
        the parent ``task`` row — the gateway never has to forward
        ``project_id`` separately, and never has to pre-fetch the task
        just to check ownership. If the task is missing or its
        ``user_id`` does not match the supplied one, returns ``None``
        without writing — caller treats this as a benign no-op (handles
        the deletion-race + foreign-task cases identically).

        ``seq`` is server-assigned per-task monotonic via ``SELECT ...
        FOR UPDATE`` on the parent task row. Concurrent writers from
        api-gateway (user_message) and the agent stream (assistant
        events) serialise on the same lock — cheap because it's per
        task.

        ``turn_seq``: caller passes ``0`` for the user_message (always
        first event of a turn) and ``-1`` to ask the server to assign
        ``MAX(turn_seq) + 1`` for the given ``prompt_request_id``.
        Used for permission_resolved / question_answered rows that
        slot in after the streaming events.

        Idempotency: ``user_message`` at turn_seq=0 and ``turn_complete``
        once per turn are deduped on ``(task_id, prompt_request_id,
        kind, turn_seq)`` so retries don't double-insert. All other
        kinds always insert — repeated streaming events are real, not
        duplicates.
        """
        async with self._session_factory() as session:
            # Lock task row + validate ownership in one round-trip. The project's company rides
            # along as a subquery, so the lock stays on the task row alone (ADR-121).
            task_row = await session.execute(
                select(
                    Task.id,
                    Task.project_id,
                    Task.user_id,
                    _project_company_column(Task.project_id),
                )
                .where(Task.id == task_id)
                .with_for_update(of=Task),
            )
            task_match = task_row.one_or_none()
            if task_match is None:
                logger.warning(
                    "append_chat_message: task %s missing — skipping (kind=%s)",
                    task_id, kind,
                )
                return None
            _task_id, project_id, task_user_id, project_company_id = task_match
            if task_user_id != user_id:
                logger.warning(
                    "append_chat_message: user_id mismatch for task %s "
                    "(supplied=%s, task=%s) — skipping",
                    task_id, user_id, task_user_id,
                )
                return None

            if prompt_request_id and kind in _IDEMPOTENT_CHAT_KINDS:
                existing = await session.execute(
                    select(ChatMessage)
                    .where(ChatMessage.task_id == task_id)
                    .where(ChatMessage.prompt_request_id == prompt_request_id)
                    .where(ChatMessage.kind == kind)
                    .where(ChatMessage.turn_seq == turn_seq),
                )
                row = existing.scalar_one_or_none()
                if row is not None:
                    return row

            # A turn ends exactly once — ONE row, in one place. But which of the
            # racing producers gets to say HOW it ended is decided by authority,
            # not by arrival order.
            #
            # Second terminals are real: the agent replying just as its watchdog
            # fires, the orchestrator reporting a failed dispatch for a turn the
            # gateway already closed. Keeping the FIRST was wrong in both of the
            # cases it was written for. Observed live 2026-08-06 (task ddc545bb):
            # the gateway wrote ``agent_disconnected`` when its grace expired at
            # 08:39:38, the dispatch retry re-ran the same turn, and the agent
            # completed it at 08:41:34 — 87 s of real work with no error. The
            # completion was dropped as "late" and the transcript kept the
            # failure, under an answer the user could read.
            #
            # The order that tells the truth:
            #   * a completion outranks a failure, whenever it arrives — only
            #     the agent can produce one, and it is evidence the work
            #     finished, which no later observation can undo;
            #   * between failures the later one wins: it is the more informed
            #     account (the gateway saw a transport fact; the orchestrator
            #     gave up after exhausting its retries and can say what to do);
            #   * a repeat of what is already recorded changes nothing.
            #
            # Superseding REUSES the row — one terminal, never two — and moves
            # it to the END of the transcript when that end still belongs to
            # this turn. Keeping its original ``seq`` was the first attempt and
            # the live run showed it wrong: a superseded turn is by definition
            # one where more events arrived AFTER the first terminal, so the
            # row stayed in the middle with the retry's work rendered below
            # it. A turn's ending has to be the last thing in it, or the
            # transcript reads as work continuing past the end.
            #
            # But the tail is only safe while nothing NEWER than this turn
            # exists: once another turn's rows sit past this terminal's seq
            # (the user asked again while the old turn's verdict was still
            # being argued out between producers), moving to the tail would
            # land this turn's ending INSIDE the next turn's transcript. Then
            # the verdict changes in place, at the turn's original position.
            if prompt_request_id and kind in _TERMINAL_CHAT_KINDS:
                existing_terminal = await session.execute(
                    select(ChatMessage)
                    .where(ChatMessage.task_id == task_id)
                    .where(ChatMessage.prompt_request_id == prompt_request_id)
                    .where(ChatMessage.kind.in_(_TERMINAL_CHAT_KINDS))
                    .order_by(ChatMessage.seq)
                    .limit(1),
                )
                terminal_row = existing_terminal.scalar_one_or_none()
                if terminal_row is not None:
                    if terminal_row.kind == "turn_complete":
                        logger.info(
                            "append_chat_message: turn %s already completed; "
                            "dropping late %s",
                            prompt_request_id, kind,
                        )
                        return terminal_row
                    foreign_rows_after = await session.execute(
                        select(func.count(ChatMessage.seq))
                        .where(ChatMessage.task_id == task_id)
                        .where(ChatMessage.prompt_request_id != prompt_request_id)
                        .where(ChatMessage.seq > terminal_row.seq),
                    )
                    if int(foreign_rows_after.scalar_one()) == 0:
                        tail_seq = await session.execute(
                            select(func.coalesce(func.max(ChatMessage.seq), 0))
                            .where(ChatMessage.task_id == task_id),
                        )
                        new_seq = int(tail_seq.scalar_one()) + 1
                    else:
                        new_seq = terminal_row.seq
                    logger.info(
                        "append_chat_message: turn %s superseding its %s with "
                        "a later %s (seq %d -> %d)",
                        prompt_request_id, terminal_row.kind, kind,
                        terminal_row.seq, new_seq,
                    )
                    terminal_row.role = role
                    terminal_row.kind = kind
                    terminal_row.content = _strip_nul_text(content)
                    terminal_row.payload = carry_spent_tokens(terminal_row.payload, _strip_nul_json(payload))
                    terminal_row.seq = new_seq
                    # The edit a ``seq`` cursor cannot see. Everything above
                    # rewrote a row that already exists — possibly one sitting
                    # far below any poller's high-water mark — so without this
                    # bump the UI would keep rendering the superseded verdict
                    # until something forced a full refetch. Migration 052.
                    terminal_row.change_seq = await self._next_chat_change_seq(
                        session, task_id,
                    )
                    # Commit, not just flush: this returns early, so nothing
                    # below closes the transaction and the context manager would
                    # roll the supersede back on the way out.
                    await session.commit()
                    await session.refresh(terminal_row)
                    return terminal_row

            max_seq = await session.execute(
                select(func.coalesce(func.max(ChatMessage.seq), 0))
                .where(ChatMessage.task_id == task_id),
            )
            next_seq = int(max_seq.scalar_one()) + 1

            # Auto-pick turn_seq when caller asks (sentinel -1).  Used
            # by permission_resolved / question_answered, which arrive
            # after streaming events and need to slot at the end of
            # the current turn.
            resolved_turn_seq = turn_seq
            if turn_seq < 0 and prompt_request_id:
                max_turn_seq = await session.execute(
                    select(func.coalesce(func.max(ChatMessage.turn_seq), 0))
                    .where(ChatMessage.task_id == task_id)
                    .where(ChatMessage.prompt_request_id == prompt_request_id),
                )
                resolved_turn_seq = int(max_turn_seq.scalar_one()) + 1
            elif turn_seq < 0:
                resolved_turn_seq = 0

            # Storage invariant: text/jsonb columns cannot hold U+0000. A
            # workspace tool result can inline binary (e.g. a screenshot's
            # bytes); strip NUL here so the insert can never crash the writer.
            row = ChatMessage(
                task_id=task_id,
                user_id=user_id,
                project_id=project_id,
                company_id=project_company_id,
                session_id=session_id,
                prompt_request_id=prompt_request_id,
                role=role,
                kind=kind,
                content=_strip_nul_text(content),
                payload=_strip_nul_json(payload),
                attachments=_strip_nul_json(attachments),
                seq=next_seq,
                change_seq=await self._next_chat_change_seq(session, task_id),
                turn_seq=resolved_turn_seq,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
        return row

    @staticmethod
    async def _next_chat_change_seq(session: AsyncSession, task_id: str) -> int:
        """Allocate the task's next revision number (migration 052).

        Called only from inside ``append_chat_message``, after it has taken
        ``SELECT ... FOR UPDATE`` on the parent task row — that lock is what
        makes ``MAX + 1`` safe here, exactly as it already does for ``seq``.
        Calling it from anywhere without that lock would race.
        """
        current = await session.execute(
            select(func.coalesce(func.max(ChatMessage.change_seq), 0))
            .where(ChatMessage.task_id == task_id),
        )
        return int(current.scalar_one()) + 1

    async def list_chat_messages(
        self,
        *,
        task_id: str,
        user_id: str,
        limit: int = 500,
        before_seq: int = 0,
        since_change_seq: int = 0,
    ) -> ChatTranscriptPage:
        """Read a task's transcript in one of three shapes; see the proto.

        ``user_id`` is a defence-in-depth filter on top of the gateway's
        ownership check — if the gateway ever forgets to gate, this still
        prevents leaking another user's chat. ``limit`` is clamped at the
        servicer layer, and the cursors are mutually exclusive (also
        enforced there).

        * **tail** (no cursor) — the newest ``limit`` rows, returned oldest
          first so the UI renders without a reverse pass.
        * **page back** (``before_seq``) — the ``limit`` rows immediately
          older than that seq, same order. Paging back from the tail
          reconstructs the whole transcript with no gaps and no repeats.
        * **delta** (``since_change_seq``) — every row whose ``change_seq``
          exceeds the cursor, ordered BY ``change_seq``, not by ``seq``: a
          row edited in place long after it was written belongs at the end
          of this list, not at its original position. Callers merge by
          ``id``.

        The counters (``total_count``, ``latest_change_seq``) are computed
        for every shape, including when no rows come back — an idle delta
        poll still has to be able to advance its cursor, and the UI still
        has to be able to say how much history exists behind the window.
        """
        async with self._session_factory() as session:
            scoped = (
                select(ChatMessage)
                .where(ChatMessage.task_id == task_id)
                .where(ChatMessage.user_id == user_id)
            )
            if since_change_seq > 0:
                # No ``limit``: the delta is what changed since the caller
                # last looked, and silently truncating it would leave the
                # caller believing it is current when it is not. It is
                # bounded in practice by how long ago they looked.
                stmt = scoped.where(
                    ChatMessage.change_seq > since_change_seq,
                ).order_by(ChatMessage.change_seq)
                rows = list((await session.execute(stmt)).scalars().all())
                reverse = False
            else:
                stmt = scoped
                if before_seq > 0:
                    stmt = stmt.where(ChatMessage.seq < before_seq)
                stmt = stmt.order_by(ChatMessage.seq.desc()).limit(limit)
                rows = list((await session.execute(stmt)).scalars().all())
                reverse = True
            if reverse:
                rows.reverse()

            totals = await session.execute(
                select(
                    func.count(),
                    func.coalesce(func.max(ChatMessage.change_seq), 0),
                    func.coalesce(func.min(ChatMessage.seq), 0),
                )
                .where(ChatMessage.task_id == task_id)
                .where(ChatMessage.user_id == user_id),
            )
            total_count, latest_change_seq, first_seq = totals.one()

        oldest_seq = min((r.seq for r in rows), default=0)
        # Only the windowed shapes can speak about the head of the
        # transcript. A delta says nothing about it — its rows are whatever
        # changed, from anywhere — so it never claims there is more before.
        has_more_before = (
            since_change_seq <= 0
            and bool(rows)
            and oldest_seq > int(first_seq)
        )
        return ChatTranscriptPage(
            messages=rows,
            has_more_before=has_more_before,
            oldest_seq=oldest_seq,
            latest_change_seq=int(latest_change_seq),
            total_count=int(total_count),
        )

    async def get_turn_chat_rows(
        self,
        *,
        task_id: str,
        user_id: str,
        prompt_request_id: str,
    ) -> list[ChatMessage]:
        """Every row of ONE turn, however deep in the transcript it sits.

        Exists so callers stop reading a tail window and searching it. Backed
        by ``ix_chat_messages_task_turn``.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ChatMessage)
                .where(ChatMessage.task_id == task_id)
                .where(ChatMessage.user_id == user_id)
                .where(ChatMessage.prompt_request_id == prompt_request_id)
                .order_by(ChatMessage.seq),
            )
            return list(result.scalars().all())

    async def find_chat_rows_by_question(
        self,
        *,
        task_id: str,
        user_id: str,
        question_id: str,
    ) -> list[ChatMessage]:
        """Every row of the task carrying ``question_id`` in its payload.

        Answering a question card must not depend on how much has been said
        since it was raised. Scoped to one task, so this is a small scan
        rather than a table-wide one; an expression index is the answer if a
        transcript ever grows enough to make it matter.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ChatMessage)
                .where(ChatMessage.task_id == task_id)
                .where(ChatMessage.user_id == user_id)
                .where(ChatMessage.payload["question_id"].astext == question_id)
                .order_by(ChatMessage.seq),
            )
            return list(result.scalars().all())

    async def get_task_token_summary(self, task_id: str) -> TokenSummary:
        """The tokens a task's turns spent, by kind (``state_service.token_summary``).

        Reads only the ``tokens`` of the task's ``turn_complete`` and ``error`` rows — this service's own —
        and sums them in Python: a task's terminal rows are a few per turn. The caps live in the task's
        opaque ``backend_config_json``; the gateway compares them.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ChatMessage.kind, ChatMessage.payload["tokens"])
                .where(ChatMessage.task_id == task_id)
                .where(ChatMessage.kind.in_(("turn_complete", "error"))),
            )
            return summarize((str(kind), tokens) for kind, tokens in result.all())
