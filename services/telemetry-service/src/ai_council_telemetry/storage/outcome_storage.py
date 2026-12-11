"""What a closed session left behind: the session_outcome rows, the closed sessions still owed
one, and the files edited during and after a session that an outcome is measured from.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ai_council_shared.hook_events import HookEvent
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from sqlalchemy import (
    func,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.storage.common import _TRANSIENT_DB_ERRORS
from ai_council_telemetry.storage.models import (
    AgentSession,
    ClientHookEvent,
    SessionOutcome,
)


@dataclass(frozen=True)
class ClosedSessionRow:
    """A closed agent_session row plus files edited during the session.

    ``edited_files`` is the DISTINCT set of ``payload->>'file_path'`` values
    from ``client_hook_event`` rows with ``event_type = 'file_edit'`` whose
    ``occurred_at`` falls between ``started_at`` and ``ended_at``. This is
    the single source of truth for per-session file activity — there is no
    denormalised column on ``agent_session``.
    """

    session_id: str
    project_id: str | None
    user_id: str | None
    started_at: datetime
    ended_at: datetime
    last_activity_at: datetime
    edited_files: list[str]


class OutcomeStorage:
    """Session outcomes and the queries that feed them, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    @circuit_breaker("telemetry_db_write", fail_max=10, reset_timeout=30.0)
    @retry_with_backoff(
        max_attempts=3,
        min_wait=0.1,
        max_wait=2.0,
        retry_on=_TRANSIENT_DB_ERRORS,
    )
    async def upsert_session_outcome(self, values: dict[str, Any]) -> None:
        """Upsert a session_outcome row.

        ``values`` must include ``session_id`` and ``measured_at``.
        ``smells_introduced`` is a generated column and is stripped
        before insertion.
        """
        payload = {k: v for k, v in values.items() if k != "smells_introduced"}
        if "session_id" not in payload:
            raise ValueError("session_id is required")
        async with self._session_factory() as session:
            stmt = pg_insert(SessionOutcome).values(**payload)
            update_columns = {
                c: stmt.excluded[c] for c in payload if c != "session_id"
            }
            stmt = stmt.on_conflict_do_update(
                index_elements=[SessionOutcome.session_id],
                set_=update_columns,
            )
            await session.execute(stmt)
            await session.commit()

    async def find_sessions_needing_outcome(
        self,
        *,
        max_sessions: int = 50,
    ) -> Sequence[ClosedSessionRow]:
        """Find closed sessions that have no outcome computed yet.

        Returns sessions where ``ended_at IS NOT NULL`` and ``ended_at``
        is at least 5 minutes in the past, and no matching
        ``session_outcome`` row exists. Ordered by ``ended_at ASC``
        (oldest first) so the workflow processes a consistent queue.

        ``edited_files`` for each returned row is the DISTINCT set of
        ``payload->>'file_path'`` values from ``client_hook_event`` rows
        with ``event_type = 'file_edit'`` whose ``occurred_at`` falls
        inside ``[started_at, ended_at]``.

        Only sessions with at least one in-window ``file_edit`` are
        returned. An edit-less session has nothing to attribute, and
        returning the (potentially hundreds of) mcp-server
        boundary-detector rows whose id never matched a hook event would
        starve this bounded ``max_sessions`` queue with permanent no-ops —
        they never receive an outcome, so they would resurface every run
        and block real sessions from ever being processed.
        """
        from datetime import timedelta

        cutoff = datetime.now(UTC) - timedelta(minutes=5)
        async with self._session_factory() as session:
            # Stage 1: pick the queue of closed sessions needing outcome.
            # Gate on the presence of at least one in-window ``file_edit``
            # so edit-less ghost rows cannot starve the bounded queue.
            has_in_window_edit = (
                select(1)
                .where(
                    ClientHookEvent.event_type == HookEvent.FILE_EDIT,
                    ClientHookEvent.session_id == AgentSession.session_id,
                    ClientHookEvent.occurred_at >= AgentSession.started_at,
                    ClientHookEvent.occurred_at <= AgentSession.ended_at,
                )
                .exists()
            )
            base_stmt = (
                select(
                    AgentSession.session_id,
                    AgentSession.project_id,
                    AgentSession.user_id,
                    AgentSession.started_at,
                    AgentSession.ended_at,
                    AgentSession.last_activity_at,
                )
                .where(
                    AgentSession.ended_at.isnot(None),
                    AgentSession.ended_at <= cutoff,
                    AgentSession.session_id.notin_(
                        select(SessionOutcome.session_id),
                    ),
                    has_in_window_edit,
                )
                .order_by(AgentSession.ended_at.asc())
                .limit(max_sessions)
            )
            base_result = await session.execute(base_stmt)
            base_rows = list(base_result.all())
            if not base_rows:
                return []

            # Stage 2: batch-aggregate edited files per session_id. One
            # query per batch, not per row — this stays O(1) round-trips
            # so latency does not scale with queue depth.
            ids_to_window = {
                r.session_id: (r.started_at, r.ended_at) for r in base_rows
            }
            session_ids = list(ids_to_window.keys())

            edit_file_path = ClientHookEvent.payload["file_path"].as_string()
            edit_stmt = (
                select(
                    ClientHookEvent.session_id,
                    edit_file_path.label("file_path"),
                    ClientHookEvent.occurred_at,
                )
                .where(
                    ClientHookEvent.event_type == HookEvent.FILE_EDIT,
                    ClientHookEvent.session_id.in_(session_ids),
                    edit_file_path.isnot(None),
                )
            )
            edit_result = await session.execute(edit_stmt)

            per_session_files: dict[str, set[str]] = {
                sid: set() for sid in session_ids
            }
            for sid, file_path, occurred_at in edit_result.all():
                window = ids_to_window.get(sid)
                if window is None or not file_path:
                    continue
                started_at, ended_at = window
                # Exclude events outside the session's time window. A
                # well-behaved hook cannot fire outside [started_at,
                # ended_at], but clock drift or a delayed dispatcher can
                # land an event late — we refuse to attribute it.
                if occurred_at < started_at or occurred_at > ended_at:
                    continue
                per_session_files[sid].add(file_path)

        return [
            ClosedSessionRow(
                session_id=r.session_id,
                project_id=str(r.project_id) if r.project_id else None,
                user_id=str(r.user_id) if r.user_id else None,
                started_at=r.started_at,
                ended_at=r.ended_at,
                last_activity_at=r.last_activity_at,
                edited_files=sorted(per_session_files.get(r.session_id, set())),
            )
            for r in base_rows
        ]

    async def find_file_edits_after_session(
        self,
        *,
        file_paths: list[str],
        after: datetime,
        before: datetime,
        exclude_session_id: str,
    ) -> list[str]:
        """Find which of the given file paths were edited by a different
        session in the time window ``(after, before]``.

        Checks ``client_hook_event`` rows with ``event_type = 'file_edit'``
        and ``payload->>'file_path'`` matching one of the given paths.
        """
        if not file_paths:
            return []
        async with self._session_factory() as session:
            # Use a raw-ish query for JSONB extraction
            stmt = (
                select(
                    func.distinct(
                        ClientHookEvent.payload["file_path"].as_string()
                    )
                )
                .where(
                    ClientHookEvent.event_type == HookEvent.FILE_EDIT,
                    ClientHookEvent.occurred_at > after,
                    ClientHookEvent.occurred_at <= before,
                    ClientHookEvent.session_id != exclude_session_id,
                    ClientHookEvent.payload["file_path"]
                    .as_string()
                    .in_(file_paths),
                )
            )
            result = await session.execute(stmt)
            return [row for row in result.scalars().all() if row is not None]

    async def session_file_activity(
        self,
        *,
        session_id: str,
        since: datetime | None,
        before: datetime | None,
    ) -> tuple[list[str], list[str]]:
        """The distinct files a session edited and read in ``(since, before]``.

        Returns ``(edited, read)`` — both channels, unreduced. Which of them a knowledge entry
        should cite is a policy decision and lives in
        :func:`ai_council_telemetry.cited_files.select_cited_files`, so it can be tested
        without a database.

        ``since`` defaults to the session's own ``started_at``: the first entry of a session has
        no previous `store_knowledge` to measure from. An unknown session yields two empty
        lists rather than raising — the caller is a fire-and-forget hook, and a missing session
        means "nothing to cite", not a failure.
        """
        file_path = ClientHookEvent.payload["file_path"].as_string()
        async with self._session_factory() as session:
            if since is None:
                started = await session.execute(
                    select(AgentSession.started_at).where(
                        AgentSession.session_id == session_id,
                    ),
                )
                since = started.scalar_one_or_none()
                if since is None:
                    return [], []

            conditions = [
                ClientHookEvent.session_id == session_id,
                ClientHookEvent.occurred_at > since,
                file_path.isnot(None),
            ]
            if before is not None:
                # Exclusive upper bound so the window cannot drift while the call is in
                # flight, and so a file this very turn touches after the call is not attributed
                # to the entry being written now.
                conditions.append(ClientHookEvent.occurred_at <= before)

            # `.distinct()` on the statement, NOT `func.distinct(col)` as a second select
            # column: Postgres has no such function and answers "syntax error at or near
            # distinct". Measured live — the unit tests cover the selection POLICY, which is
            # pure, so nothing there could reach the SQL. What this needs is DISTINCT over the
            # (event_type, file_path) pair, which is exactly what the statement-level form gives.
            stmt = select(
                ClientHookEvent.event_type,
                file_path.label("file_path"),
            ).where(
                ClientHookEvent.event_type.in_((HookEvent.FILE_EDIT, HookEvent.FILE_READ)),
                *conditions,
            ).distinct()
            rows = (await session.execute(stmt)).all()

        edited = [path for kind, path in rows if kind == HookEvent.FILE_EDIT and path]
        read = [path for kind, path in rows if kind == HookEvent.FILE_READ and path]
        return edited, read
